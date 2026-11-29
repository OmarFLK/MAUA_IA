from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from backend.conversations import load_state, save_state
from backend.scope_guardrail import ScopeAction, classify_scope
from backend.semantic_rag import retrieve_chunks
from semob_ai.conversation.models import ConversationResponse
from semob_ai.conversation.service import ConversationEngine
from semob_ai.guardrails.scope import is_conversational_message
from semob_ai.analytics.query_plan import DatePeriod
from semob_ai.conversation.service import SCOPE_REFUSAL


class AssistantMode(str, Enum):
    CMOB = "cmob"
    GENERAL = "general"


@dataclass(frozen=True)
class PreparedAssistantResponse:
    mode: AssistantMode
    kind: str
    answer: str | None = None
    llm_context: str = ""
    local_only: bool = False
    conversation: ConversationResponse | None = None
    sources: tuple[str, ...] = ()


class AssistantPipeline(Protocol):
    mode: AssistantMode
    adapter_name: str | None

    async def prepare(
        self,
        user_id: str,
        conversation_id: str,
        question: str,
        history: list[dict[str, str]],
        default_period: DatePeriod | None = None,
    ) -> PreparedAssistantResponse: ...


class CMobAssistant:
    """Specialized pipeline. A future CMob adapter belongs here, not in the shared provider."""

    mode = AssistantMode.CMOB
    adapter_name: str | None = None

    def __init__(self, engine: ConversationEngine, rag_database: Path):
        self.engine = engine
        self.rag_database = rag_database

    async def prepare(
        self,
        user_id: str,
        conversation_id: str,
        question: str,
        history: list[dict[str, str]],
        default_period: DatePeriod | None = None,
    ) -> PreparedAssistantResponse:
        state = await load_state(user_id, conversation_id, assistant_mode=self.mode.value)
        scope = await classify_scope(question, state, history)
        if scope != ScopeAction.IN_SCOPE:
            return PreparedAssistantResponse(
                mode=self.mode,
                kind="out_of_scope" if scope == ScopeAction.OUT_OF_SCOPE else "clarification",
                answer=SCOPE_REFUSAL if scope == ScopeAction.OUT_OF_SCOPE else (
                    "Você quer analisar qual indicador ou assunto do SEMOB? "
                    "Me conte o objetivo e, se for uma comparação, o período."
                ),
                local_only=True,
            )
        try:
            conversation = self.engine.handle(
                user_id,
                conversation_id,
                question,
                history=history,
                state=state,
                default_period=default_period,
            )
        except FileNotFoundError:
            return PreparedAssistantResponse(
                mode=self.mode,
                kind="analytics_unavailable",
                answer=(
                    "A base analitica da SEMOB ainda nao esta carregada neste servidor. "
                    "Nao vou inventar numeros: para responder essa consulta, o Render precisa receber "
                    "o arquivo autorizado `semob.duckdb` configurado em `SEMOB_DATABASE_PATH`."
                ),
                local_only=True,
            )
        if conversation.kind == "analytics":
            await save_state(conversation.state, assistant_mode=self.mode.value)
            if conversation.resolution.plan and conversation.resolution.plan.dimensions:
                return PreparedAssistantResponse(
                    mode=self.mode, kind=conversation.kind, answer=conversation.answer,
                    local_only=True, conversation=conversation,
                )
        if conversation.kind in {"out_of_scope", "clarification"}:
            return PreparedAssistantResponse(
                mode=self.mode,
                kind=conversation.kind,
                answer=conversation.answer,
                local_only=True,
                conversation=conversation,
            )

        rag_query = (
            conversation.resolution.resolved_question
            if conversation.resolution.is_follow_up
            else question
        )
        social = is_conversational_message(question)
        chunks = []
        if not social and conversation.kind != "analytics":
            chunks = await retrieve_chunks(rag_query, limit=4, local_database=self.rag_database)

        context_parts = [conversation.llm_context] if conversation.llm_context else []
        if social:
            context_parts.append(
                "A mensagem atual é uma conversa de apresentação, ajuda ou teste de funcionamento. "
                "Responda diretamente e com naturalidade. Se perguntarem como pode ajudar, explique "
                "suas capacidades com exemplos úteis para o dashboard, como analisar indicadores, "
                "explicar conceitos, interpretar resultados e organizar textos ou ideias. "
                "Não recuse a mensagem por falta da palavra SEMOB, não repita números de consultas "
                "anteriores e não alegue ter feito diagnósticos da infraestrutura. "
                "Uma recusa antiga no histórico não se aplica a esta interação."
            )
        context_parts.extend(
            f"[{chunk.source}#trecho-{chunk.chunk_index}] {chunk.text}" for chunk in chunks
        )
        return PreparedAssistantResponse(
            mode=self.mode,
            kind=conversation.kind,
            answer=conversation.answer,
            llm_context="\n\n".join(context_parts),
            conversation=conversation,
            sources=tuple(dict.fromkeys(chunk.source for chunk in chunks)),
        )


class GeneralAssistant:
    """General-purpose pipeline with no CMob retrieval, analytics, guardrails or state."""

    mode = AssistantMode.GENERAL
    adapter_name: str | None = None

    async def prepare(
        self,
        user_id: str,
        conversation_id: str,
        question: str,
        history: list[dict[str, str]],
        default_period: DatePeriod | None = None,
    ) -> PreparedAssistantResponse:
        del user_id, conversation_id, question, history, default_period
        return PreparedAssistantResponse(mode=self.mode, kind="general")


class AssistantRegistry:
    def __init__(self, *pipelines: AssistantPipeline):
        self._pipelines = {pipeline.mode: pipeline for pipeline in pipelines}

    def get(self, mode: AssistantMode) -> AssistantPipeline:
        return self._pipelines[mode]
