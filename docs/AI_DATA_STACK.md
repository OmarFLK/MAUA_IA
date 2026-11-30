# Jev, cache e recuperação semântica CMob

## Responsabilidades e fluxo

SEMOB Flutter → Dart/Shelf (`POST /api/v1/assistant`) → `backend/integration.py` (`POST /api/integrations/semob/chat`) → `CMobAssistant.prepare` em `backend/assistants.py` → guardrail → executor/RAG → Barô, quando necessário. O modo general não entra no guardrail nem no RAG CMob.

Antes desta alteração já existia a política `check_scope` em `semob_ai/guardrails/scope.py`, aplicada por `ConversationEngine.handle`. Ela permite transporte, análise de dados, apoio ao trabalho e conversas de ajuda. Foi reaproveitada, inclusive como fallback e recusa explícita prioritária. Controle de acesso não é delegado a nenhum modelo.

Com Jev desligado ou indisponível, continuações contendo somente período, como “e no mês passado?”, pedem esclarecimento quando não existe estado analítico anterior. “Explique melhor” também pede assunto quando a conversa está vazia. Essas decisões locais retornam antes de análise, recuperação ou chamada ao Barô; continuações de uma análise existente permanecem permitidas.

## Jev

`backend/scope_guardrail.py` chama `POST https://api.typesafe.ai/v1/systemone` com Bearer e uma Choice de três opções. Envia somente mensagem e um resumo limitado do assunto anterior, sem resultados, trechos, respostas completas, IDs, cookies ou chaves. O contexto é carregado pela sessão autorizada, não por parâmetros de identidade do navegador.

```dotenv
JEV_SCOPE_ENABLED=false
JEV_API_KEY=
JEV_MODEL=jev-1.14.0
JEV_TIMEOUT_SECONDS=2
JEV_SCOPE_MIN_PROBABILITY=0.8
```

Ative somente depois de configurar chave/saldo e validar o limiar em português. `in_scope` continua; `out_of_scope` responde com o foco do portal; `ambiguous` ou baixa probabilidade pede esclarecimento. Timeout, erro HTTP ou resposta inválida usa o guardrail local existente. Confiança/probabilidade não são garantia factual. A implementação não inclui novas permissões, ferramentas autônomas ou cálculos por Jev. [API oficial](https://docs.typesafe.ai/api/system-one), [Choice](https://docs.typesafe.ai/primitives/choice), [limitações](https://docs.typesafe.ai/model-jaggedness).

## Cache Redis compatível

`backend/cache.py`: pool limitado, timeout total curto, backoff em falhas, TTL com jitter e tamanho máximo. São cacheados embeddings de consultas e resultados de recuperação de um corpus institucional compartilhado, nunca sessões/histórico ou respostas finais. Chaves incluem fingerprint do encoder, corpus, consulta resolvida e configuração do ranking. A ponte de publicação do corpus é lida diretamente no PostgreSQL antes do cache.

```dotenv
CACHE_ENABLED=false
REDIS_URL=
CACHE_PREFIX=maua:production
CACHE_TIMEOUT_MS=250
CACHE_MAX_BYTES=524288
```

Use namespace de ambiente e serviço. Redis é descartável; sua indisponibilidade faz consultar a origem, sem fingir que o PostgreSQL está disponível. O código usa somente comandos básicos compatíveis com Valkey. Não colocar arquivos grandes ou filas duráveis no mesmo serviço de cache.

## pgvector e embeddings reais

`backend/semantic_rag.py`, `semob_ai/rag/semantic.py` e `migrations/rag/001_semantic.sql` implementam corpus versionado, busca lexical em português + vetorial exata e RRF. O índice é propriedade do MAUA_IA, no seu DATABASE_URL. MongoDB do SEMOB e DuckDB analítico não são substituídos.

O encoder CPU/ONNX usa os pesos INT8 de `Xenova/paraphrase-multilingual-MiniLM-L12-v2`, revisão `2c4055b12046f11709e9df2c122e59ffbdc2f900`. ONNX Runtime 1.32.0 executa uma sequência por vez, com até 128 tokens, mean pooling e normalização. SentencePiece 0.2.1 usa o tokenizador original com revisão fixa, mapeamento XLM-RoBERTa e interpreta marcadores especiais escritos pelo usuário como texto literal. Isso reduz a memória em relação à variante anterior e evita carregar dois vocabulários. O manifesto inclui as duas origens e hashes; qualquer troca exige reindexação. A dimensão 384 sozinha não estabelece compatibilidade. Pesos não são baixados no chat. [Artefato público](https://huggingface.co/Xenova/paraphrase-multilingual-MiniLM-L12-v2).

Preparação local/staging, com DATABASE_URL de desenvolvimento e JWT_SECRET de teste fornecidos pelo ambiente:

```text
python -m pip install -r requirements-rag.txt
python -m scripts.prepare_embedding_model
python -m scripts.index_semantic_documents --migrate --documents knowledge --source-dataset-id ID_REAL_DA_FONTE
```

A flag `--migrate` é explícita e exige permissão de extensão/schema. Não roda em requisições. Depois da publicação validada, configure:

```dotenv
RAG_BACKEND=pgvector
EMBEDDING_MODEL_PATH=models/semob-multilingual
```

Não inventar `source-dataset-id`: omita se não há manifesto comum, e trate alinhamento com Mongo/DuckDB como desconhecido. A ingestão aceita somente os documentos textuais institucionais autorizados no diretório fornecido, recusa caminhos resolvidos fora da raiz, limita arquivos/trechos e reutiliza embeddings de trechos inalterados. Publica tudo em uma transação e detecta outra publicação concorrente. Documentos retirados deixam a versão ativa; versões anteriores permanecem para rollback e precisam de política de retenção antes de uso com dados privados. Uploads privados por pessoa e ACLs de documentos individuais não fazem parte deste corpus compartilhado.

Busca vetorial é exata inicialmente. HNSW pode ser adicionado por migration e benchmark quando o volume justificar. O índice lexical usa stemming português; resultados são fundidos por ranking. Não usar vetores de hash do índice SQLite antigo como se fossem embeddings semânticos. Documentos recuperados continuam sendo evidência não confiável quanto a instruções. Cálculos, cobertura e datas ficam no executor existente.

## Docker e deploy

O Dockerfile instala os extras RAG e prepara as revisões fixadas durante o build; o encoder só é carregado quando usado. O workflow testa a imagem com limite real de 512 MiB, executando imports da API, encoder e consulta analítica. O teste exige pico inferior a 470 MiB para reservar memória. A prontidão verifica hashes e uma inferência real fora do event loop. Isso não substitui monitoramento do tráfego concorrente em produção.

O override `compose.ai.yaml` fornece pgvector e Valkey localmente:

```text
docker compose -f docker-compose.yml -f compose.ai.yaml up --build
docker compose -f docker-compose.yml -f compose.ai.yaml run --rm backend python -m scripts.index_semantic_documents --migrate
```

Após indexar, habilite RAG_BACKEND no ambiente e reinicie. Na nuvem, criar Render Key Value na mesma região e aplicar a migration ao Neon da IA, com backup e permissões apropriadas. Chaves TypeSafe, URLs e credenciais pertencem aos ambientes dos backends. As primeiras conexões/contas/saldo dependem do proprietário quando não houver automação autenticada.

Rollback: `RAG_BACKEND=local`, `CACHE_ENABLED=false` e `JEV_SCOPE_ENABLED=false`. Isso mantém os arquivos SQLite/DuckDB e a política local anteriores. Não apagar corpus, usuários ou histórico como parte de um rollback imediato.

## Testar

`python -m pytest backend tests -q` executa a regressão com provedores simulados. Para testar o encoder e o banco de verdade, forneça `SEMOB_TEST_MODEL_PATH`, `SEMOB_TEST_RAG_DATABASE_URL` e `SEMOB_TEST_REDIS_URL` em ambiente de testes. O teste do índice exige conexão loopback e não aceita host de produção. O workflow `ai-stack.yml` fornece PostgreSQL/pgvector e Valkey nativos em Linux.

Localmente também foi usado PostgreSQL/pgvector via PGlite/WASM e Valkey/WASM para testar no Windows sem Docker. Essa validação verifica SQL e protocolo, mas não substitui benchmark ou ensaio operacional nas versões nativas de produção. Chamada paga ao Jev e CI remoto só podem ser afirmados depois de executados.
