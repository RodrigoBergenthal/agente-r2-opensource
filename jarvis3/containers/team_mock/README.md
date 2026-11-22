# Jarvis 3.0 — Team Mock Server (P1.3)

Servidor HTTP mock **100% stdlib** (`http.server.ThreadingHTTPServer` + `threading`), sem dependências externas e com bind estrito em `127.0.0.1`, para simular as equipes externas do Jarvis 3.0 (`hermes_squad`, `openbot_builder` e `docs_bot`) localmente.

## Como subir cada equipe mock

Execute na raiz do repositório (`py` = Python 3.13):

```powershell
# 1) Hermes Squad (porta 8780)
py -m jarvis3.containers.team_mock.server --role hermes_squad --port 8780

# 2) OpenBot Builder (porta 8781)
py -m jarvis3.containers.team_mock.server --role openbot_builder --port 8781

# 3) Docs Bot (porta 8782)
py -m jarvis3.containers.team_mock.server --role docs_bot --port 8782
```

### Autenticação opcional (sem hardcodar segredos)

Passe `--require-token-env <NOME_DA_VAR>` para exigir validação de token lido do ambiente em `/v1/jobs*`:

```powershell
# Bearer token (hermes_squad)
$env:HERMES_API_TOKEN = "seu-token-local"
py -m jarvis3.containers.team_mock.server --role hermes_squad --port 8780 --require-token-env HERMES_API_TOKEN

# API Key header (openbot_builder)
$env:OPENBOT_API_KEY = "sua-chave-local"
py -m jarvis3.containers.team_mock.server --role openbot_builder --port 8781 --require-token-env OPENBOT_API_KEY --auth-header-name X-OpenBot-Key
```

## Configuração no `.env` do Jarvis 3.0

Aponte as URLs base e tokens (nunca commite valores reais no repositório):

```dotenv
HERMES_BASE_URL=http://127.0.0.1:8780
HERMES_API_TOKEN=seu-token-local

OPENBOT_BASE_URL=http://127.0.0.1:8781
OPENBOT_API_KEY=sua-chave-local

DOCS_BOT_BASE_URL=http://127.0.0.1:8782
```

## Contrato REST e testes com `curl`

### 1. Healthcheck (`GET /health`)

```powershell
curl.exe -s http://127.0.0.1:8780/health
```

Resposta esperada:

```json
{"status": "healthy", "team": "hermes_squad", "active_jobs": 0}
```

### 2. Iniciar, acompanhar e coletar resultado (`hermes_squad`)

```powershell
# Iniciar job (202 Accepted)
curl.exe -s -X POST http://127.0.0.1:8780/v1/jobs `
  -H "Content-Type: application/json" `
  -d '{"job_id":"smoke-1","team":"hermes_squad","intent":"build_app","prompt":"Criar API REST de tarefas","workspace_id":"ws1","metadata":{}}'

# Substitua <REF> pelo external_ref retornado
curl.exe -s http://127.0.0.1:8780/v1/jobs/<REF>
curl.exe -s http://127.0.0.1:8780/v1/jobs/<REF>/result

# Cancelar um job em andamento
curl.exe -s -X POST http://127.0.0.1:8780/v1/jobs/<REF>/cancel
```

### 3. Resumo real com `docs_bot`

```powershell
curl.exe -s -X POST http://127.0.0.1:8782/v1/jobs `
  -H "Content-Type: application/json" `
  -d '{"job_id":"doc-1","team":"docs_bot","intent":"summarize","prompt":"Jarvis 3.0 coordena agentes especializados por voz. O servidor mock valida o contrato REST localmente.","workspace_id":"","metadata":{}}'
```

> **Segurança (`docs_bot`):** ao passar `metadata.path`, apenas arquivos `.md` e `.txt` são aceitos; caminhos sensíveis (`.env`, `.key`, `.pem`, `secrets`, etc.) são bloqueados com `error_code: "BLOCKED_PATH"`.

## Teste por voz no Jarvis 3.0

Com os mocks rodando e o `.env` configurado, inicie o Jarvis 3.0 (`py -m jarvis3.app`) e fale:

- *"Jarvis, pede pro Hermes Squad criar um protótipo de agenda."* (`build_app` → `hermes_squad`, com failover automático para `openbot_builder` se o Hermes estiver offline)
- *"Jarvis, resume o arquivo README.md pra mim."* (`read_docs` → `docs_bot`)
- *"Jarvis, cancela esse job."* (envia `POST /v1/jobs/{external_ref}/cancel`)
