# Job Finder

Serviço de coleta, normalização, deduplicação, scoring e notificação de vagas de emprego. A aplicação expõe uma API REST (FastAPI), uma interface web em `/ui` e um pipeline executável por scheduler ou manualmente.

```
[Scheduler] → [Coleta] → [Normalização] → [Filtro de perfil] → [Deduplicação]
           → [Score 0-100] → [LLM opcional] → [PostgreSQL] → [Email / Telegram]
```

---

## Stack

| Camada | Tecnologia |
|---|---|
| API | FastAPI, Pydantic, SQLAlchemy, Alembic |
| Banco | PostgreSQL 16 |
| Scheduler | APScheduler |
| LLM | Ollama (local/cloud) e OpenAI (opcional) |
| Gerenciador Python | `uv` |
| Containers | Docker e Docker Compose |
| Testes / Lint | pytest, ruff |

---

## Arquitetura

Monólito modular com adapters para fontes de vagas e providers de notificação.

| Componente | Responsabilidade |
|---|---|
| **Collector** | Coleta vagas nas fontes configuradas |
| **Normalization** | Padroniza campos (título, local, modalidade, senioridade, tecnologias) |
| **Deduplication** | Gera fingerprint estável e evita vagas duplicadas |
| **Scoring** | Filtro heurístico, score 0–100 e classificação LLM opcional |
| **Notification** | Envio imediato e digest diário (Telegram/SMTP) |
| **API** | Consulta de vagas, fontes, notificações e status |
| **Scheduler** | Dispara o pipeline em intervalo configurável |
| **PostgreSQL** | Persiste vagas, scores, notificações e histórico |

### Fluxo do pipeline

1. O scheduler (ou `POST /worker/run`) inicia a execução.
2. Cada fonte implementa `fetch_jobs()` e `normalize_job()`.
3. O filtro de perfil descarta vagas sem aderência antes de gravar.
4. Duplicatas são reconhecidas por fingerprint, URL ou mesma empresa + título + local em outra fonte.
5. O score é calculado e persistido em `job_scores`.
6. Vagas a partir do score mínimo passam pelo LLM uma única vez; o resultado é reaproveitado.
7. A partir de `IMMEDIATE_THRESHOLD`, a vaga é enviada na hora. Entre `SCORE_THRESHOLD` e ele, vai no digest diário, sem repetição.

Só uma coleta roda por vez, e só um processo (API ou worker) comanda a agenda. O controle usa advisory locks do PostgreSQL.

---

## Estrutura do Projeto

```
projeto_vagas/
├── app/
│   ├── api/              # routers FastAPI
│   ├── core/             # config, logging, database, métricas
│   ├── models/           # modelos SQLAlchemy
│   ├── schemas/          # schemas Pydantic
│   ├── services/         # normalização, deduplicação, ingestão, scoring
│   ├── scoring/          # heurístico, filtros e LLM
│   ├── sources/          # adapters de fontes de vagas
│   ├── notifications/    # adapters de notificação
│   ├── workers/          # runner e scheduler
│   ├── static/           # interface web
│   │   ├── index.html
│   │   ├── styles.css
│   │   ├── settings.js
│   │   └── app.js
│   └── main.py
├── config/
│   └── search_queries.yaml
├── migrations/           # Alembic
├── scripts/
├── tests/
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
└── .env.example
```

---

## Configuração

Quase tudo pode ser alterado em **http://localhost:8000/ui#settings**, sem reiniciar: perfil, buscas, fontes, pesos, LLM, notificações e agenda. Cada campo mostra de onde vem o valor, nesta ordem de prioridade:

**painel > `.env` > `config/search_queries.yaml` > padrão**

As opções do painel ficam na tabela `app_settings`. Tokens e senhas podem ser gravados, mas nunca são devolvidos pela API; no banco, ficam em texto puro, como no `.env`. Banco, logs e acesso à API são configurados só no `.env`.

### Adicionar fontes

Em **Fontes → Adicionar fonte**, cole o endereço e use **Testar antes** para ver as primeiras vagas. O formato é reconhecido sozinho:

- página de vagas de uma empresa no Greenhouse, Lever ou Ashby;
- feed RSS ou Atom;
- API JSON (se o reconhecimento falhar, informe os nomes dos campos).

Páginas comuns sem feed não são suportadas, e endereços da rede interna são bloqueados.

### Cores de match

Azul é match alto (nota a partir de 75), amarelo é médio (60 a 74) e vermelho é baixo (menos de 60). Os limites seguem as faixas em **Configurações → Pontuação**.

### Acesso pela rede

Por padrão, API e banco só aceitam conexões da própria máquina. Para abrir a API na rede local:

```env
API_BIND=0.0.0.0
API_TOKEN=um-valor-longo-e-aleatorio
ALLOWED_HOSTS=localhost,127.0.0.1,api,192.168.0.10
```

Com `API_TOKEN`, a interface pede o token, e as chamadas usam `Authorization: Bearer <token>`.

### Arquivo `.env`

Copie o arquivo de exemplo e ajuste as variáveis:

```bash
cp .env.example .env
```

### Variáveis principais

| Variável | Padrão | Descrição |
|---|---|---|
| `APP_ENV` | `development` | Ambiente da aplicação |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@localhost:5432/job_finder` | Conexão PostgreSQL |
| `API_TOKEN` | — | Exige token de acesso, se definido |
| `SCORE_THRESHOLD` | `60` | Score mínimo para digest |
| `IMMEDIATE_THRESHOLD` | `90` | Score mínimo para envio imediato |
| `LLM_PROVIDER` | `auto` | `ollama`, `openai`, `auto` ou `disabled` |
| `LLM_ENABLED` | `true` | Habilita classificação por LLM |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | — | Credenciais do Telegram |
| `SMTP_HOST` / `SMTP_TO` | — | Credenciais SMTP |
| `SCHEDULER_ENABLED` | `true` | Liga o scheduler |
| `SCHEDULER_INTERVAL_MINUTES` | `60` | Intervalo de coleta |
| `DIGEST_ENABLED` / `DIGEST_TIME` | `true` / `08:00` | Digest diário |
| `LOG_FORMAT` | `text` | `text` ou `json` |

### Queries de busca

As buscas são externalizadas em `config/search_queries.yaml` (seções `simple`, `boolean`, `search_profiles`, `settings` e `throttling`). O arquivo é o ponto de partida: depois que as buscas são salvas no painel, o painel prevalece.

---

## Como Executar

### Docker (recomendado)

```bash
cp .env.example .env
docker compose up --build -d
```

Serviços iniciados:

- API: http://localhost:8000
- Swagger: http://localhost:8000/docs
- Frontend: http://localhost:8000/ui
- PostgreSQL: `localhost:5432`

As migrações Alembic são executadas automaticamente no start do container da API.

### Worker / scheduler

```bash
docker compose --profile worker up --build -d
# ou
docker compose --profile scheduler up --build -d
```

### Sem Docker

```bash
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload

# em outro terminal
uv run python -m app.workers.scheduler
```

### LLM (opcional)

O LLM só classifica vagas que já passaram pelo filtro heurístico, mantendo o custo controlado.

**Ollama local:**

```bash
docker compose --profile ollama up -d
docker exec projeto_vagas-ollama-1 ollama pull llama3.1:8b
```

```env
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://ollama:11434
OLLAMA_MODEL=llama3.1:8b
```

**Ollama Cloud:**

```env
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=https://ollama.com
OLLAMA_API_KEY=sua_key
OLLAMA_MODEL=gpt-oss:20b-cloud
```

Para desabilitar: `LLM_PROVIDER=disabled`.

---

## API

Documentação interativa em `/docs` e `/redoc`.

Exemplos:

```bash
curl http://localhost:8000/health
curl "http://localhost:8000/jobs/recommended?threshold=60&limit=5"
curl -X POST http://localhost:8000/sources/ingest/linkedin
curl -X POST http://localhost:8000/worker/run
```

---

## Frontend

A interface em `/ui` é um SPA estático (HTML/CSS/JS, sem build) servido pelo FastAPI. Ela consome a mesma API por caminhos relativos, sem necessidade de CORS adicional.

Views disponíveis:

- **Dashboard:** KPIs, classificação por score, execuções recentes e saúde dos componentes.
- **Vagas:** recomendadas, listagem paginada com filtros e busca textual.
- **Fontes:** adicionar, testar, pausar e remover fontes; coleta individual ou em lote.
- **Notificações:** providers, digest, histórico e envio de teste.
- **Scoring / LLM:** status do provider, classificação manual e recomputação.
- **Configurações:** todas as opções do projeto, com validação e restauração por campo.
- **Worker:** status do scheduler e execução manual do pipeline/digest.
- **Sistema:** health, observabilidade, métricas e resposta do root.

### Como testar a API com o frontend

1. Suba o banco e a API:

   ```bash
   cp .env.example .env
   docker compose up --build -d
   ```

2. Abra http://localhost:8000/ui e confirme que o badge de health fica **ok** no topo e na sidebar.

3. Popule o banco pela própria interface:
   - Acesse **Fontes** → **Ingerir** em uma fonte (ex.: `linkedin`), ou marque várias e use **Ingerir selecionadas**.
   - Alternativamente, em **Worker**, clique em **Rodar pipeline**.

4. Volte para **Vagas** → **Recomendadas** e ajuste o threshold. Clique em **Detalhes** para ver o JSON da vaga e **Recomputar score**.

5. Valide os demais fluxos:
   - **Fontes** → **Preview** de uma fonte (mostra score sem persistir).
   - **Notificações** → **Enviar teste** (sem credenciais retorna payload de exemplo).
   - **Scoring / LLM** → **Classificar** (requer LLM habilitado).
   - **Sistema** → confira `/health/db`, `/metrics` e `/observability`.

6. Para validar a API fora da interface, use o Swagger em http://localhost:8000/docs ou os exemplos `curl` acima.

> Se a interface abrir, mas as listas retornarem erro de banco, verifique `docker compose ps` e os logs com `docker compose logs -f api`. O dashboard usa requisições independentes (`Promise.allSettled`), portanto permanece funcional mesmo com o banco indisponível.

---

## Notificações

Implementadas via interface `NotificationProvider`:

- Telegram (Bot API)
- Email (SMTP)
- Pontos de extensão para WhatsApp, Discord e Slack

Cada notificação inclui título, empresa, local, modalidade, senioridade, score, tecnologias, justificativa, gaps e link de candidatura.

---

## Testes e Qualidade

```bash
uv run pytest
uv run ruff check app tests
```

Fontes externas são mockadas, e os testes ignoram o `.env`. Os de integração precisam de um PostgreSQL **descartável**, pois limpam as tabelas; sem ele, são pulados:

```bash
docker run -d --rm --name jf-test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=jf_test -p 127.0.0.1:55432:5432 postgres:16-alpine
TEST_DATABASE_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/jf_test uv run pytest
```

---

## Observabilidade

- Logs estruturados com `LOG_FORMAT=json` (pronto para Loki/Grafana).
- Métricas por execução: coletadas, novas, duplicadas, descartadas, erros por fonte, notificações e tempo.
- Prometheus: `GET /metrics`.
- Health detalhado: `GET /health/detailed`.
- Falhas em uma fonte/provider não derrubam o pipeline.

---

## Licença

Consulte [LICENSE](LICENSE).
