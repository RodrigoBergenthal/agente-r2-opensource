# Jarvis 3.0 — Contrato de Adapters, Equipas e Concorrência

**Data:** 2026-11-21  
**Dependências:** [`docs/JARVIS_3.0_AUDITORIA_2.0.md`](JARVIS_3.0_AUDITORIA_2.0.md) e [`docs/JARVIS_3.0_ARQUITETURA.md`](JARVIS_3.0_ARQUITETURA.md).  
**Objetivo:** Definir o contrato único de execução para tools locais, containers, equipas externas (Hermes, OpenBot, docs, casa), `code_agent` (Google-first) e o slot remoto `colab`, junto com a configuração concreta de equipas, endpoints e regras de concorrência.

---

## 1. Contrato Comum de Adapter / Equipa (`BaseAdapter`)

Todo especialista orquestrado pelo Núcleo B — seja um SDK Python local (`google-antigravity`), um CLI subprocess (`agent.ps1`), um container Docker (`browser_control`), um serviço HTTP/WS (Hermes/OpenBot) ou um notebook remoto (`colab`) — expõe exatamente as mesmas **5 operações**:

| Método | Assinatura Lógica | Regra de Execução |
| --- | --- | --- |
| `start` | `start(spec: JobSpec, emit: EventEmitter) -> JobHandle` | Valida argumentos, inicia o trabalho em segundo plano e retorna `JobHandle` em **< 200 ms**. Nunca bloqueia o loop da voz. |
| `status` | `status(handle: JobHandle) -> JobStatus` | Retorna estado real atual (`phase`, `elapsed_s`, `progress_pct`, `last_message`). Leitura leve, usada pelo "como vai?" e pelo HUD. |
| `cancel` | `cancel(handle: JobHandle, reason: str) -> CancelAck` | Dispara cancelamento cooperativo no worker/endpoint/processo. Se não encerrar dentro de `cancel_grace_s`, o Runtime aplica encerramento forçado. |
| `result` | `result(handle: JobHandle) -> JobResult` | Retorna o resultado final estruturado (`outcome`, resumo curto para voz, payload completo para HUD, lista de artefatos). |
| `healthcheck` | `healthcheck() -> HealthStatus` | Verifica prontidão do adapter/endpoint (`healthy` / `degraded` / `unavailable`, latência, motivo). Usado pelo Registry para failover automático `primary -> secondary`. |

### 1.1 Modelos de Dados do Contrato

```yaml
JobSpec:
  job_id: "job_20261121_143201_a9f2"   # gerado pelo JobRuntime
  team: "code_repo"                     # chave lógica de config/teams.yaml
  intent: "edit"                        # ex.: ask | plan | edit | build | research | run_notebook
  prompt: "string"                      # instrução estruturada pelo Orchestrator
  workspace_id: "jarvis-3.0"            # opcional; obrigatório para lock de workspace
  workspace_path: "C:/.../Jarvis 3.0"   # resolvido via project_context (nunca fallback silencioso)
  risk_level: 1                         # 0 (livre) | 1 (voz) | 2 (botão HUD)
  notify: "voice+hud"                   # hud_only | voice+hud | silent_until_asked
  timeout_s: 600                        # hard timeout por job
  metadata: {}                          # parâmetros específicos do adapter (ex.: model, notebook_template)

JobHandle:
  job_id: "job_20261121_143201_a9f2"
  adapter_name: "code_agent"
  backend: "antigravity"                # ou cursor | hermes_squad | colab
  external_ref: "remote-run-id-ou-pid"  # identificador no worker/endpoint para status/cancel
  started_at: "2026-11-21T14:32:01Z"

JobResult:
  job_id: "job_20261121_143201_a9f2"
  outcome:
    status: "done"                      # done | unverified | failed | started | ask
    voice_summary: "string <= 2 frases" # texto curto, seguro para o Narrator
    untrusted_payload: "<<<UNTRUSTED>>>...<<<END_UNTRUSTED>>>"
  artifacts:
    - kind: "diff"                      # diff | plan | url | file | drive_file | log
      label: "Resumo das alterações"
      uri: "file:///... ou https://drive.google.com/..."
  metrics:
    duration_ms: 18420
    backend_used: "antigravity"
    fallback_triggered: false
```

### 1.2 Integração Obrigatória com `outcome` e `<<<UNTRUSTED>>>`

Herdado e fortalecido a partir de `core/outcome.py` do 2.0 (Auditoria §2.3 e §3):

- **Estados válidos de `outcome.status`:**
  - `started`: aceito no retorno imediato de `start()` ao Gemini Live.
  - `done`: ação concluída **e verificada** (ex.: arquivo gravado, teste rodado, resposta recebida).
  - `unverified`: ação executada sem comprovação fechada (ex.: campo desktop que não suporta leitura pós-escrita). O Jarvis **nunca** pode anunciar `unverified` como "pronto e confirmado".
  - `failed`: erro explícito com `error_code` e `recoverable: bool`.
  - `ask`: o adapter precisa de desambiguação humana (ex.: `web_research` em dúvida sobre termo ouvido) — seta `awaiting_user=True` no Session Ledger.
- **Isolamento contra Prompt Injection (`<<<UNTRUSTED>>>`):**
  - Todo conteúdo vindo de repositórios, páginas web, PDFs, outputs de Hermes/OpenBot, stdout do `code_agent` ou notebooks Colab **é obrigatoriamente encapsulado** entre `<<<UNTRUSTED>>>` e `<<<END_UNTRUSTED>>>` pelo próprio `JobRuntime` antes de tocar o `Orchestrator` ou o `Live`.
  - Instruções encontradas dentro de `<<<UNTRUSTED>>>` nunca podem aprovar confirmações (`confirm_policy`), trocar modo de operação nem disparar novos jobs sem pedido explícito do Rodrigo.

### 1.3 Schema de Eventos Emitidos pelo Adapter (`EventEmitter`)

Os adapters emitem eventos tipados consumidos simultaneamente pelo **Session Ledger**, pelo **HUD 3.0** e pelo **Narrator**:

| Evento | Campos Principais | Efeito no Núcleo B |
| --- | --- | --- |
| `job_started` | `job_id`, `team`, `backend`, `workspace_id` | Grava no Ledger (`fsync`), adiciona linha no `jobs_panel` do HUD. |
| `job_progress` | `job_id`, `phase`, `message`, `progress_pct` | Atualiza HUD em tempo real. Só entra no Ledger em marcos de fase (nunca dumps brutos). **Nunca** interrompe a voz sozinho. |
| `job_awaiting_confirm` | `job_id`, `level` (`1` ou `2`), `summary`, `ttl_s` | Seta `awaiting_user=True`; Nível 1 pede confirmação por voz, Nível 2 abre `ConfirmBanner` no HUD. |
| `job_artifact` | `job_id`, `kind`, `label`, `uri` | Exibe diff/plano/link no `content_panel` do HUD; opcionalmente sincroniza para o Drive. |
| `job_done` | `job_id`, `outcome`, `artifacts`, `duration_ms` | Grava no Ledger com `announced=False`; atualiza HUD; agenda **nudge único** no `Narrator`. |
| `job_failed` | `job_id`, `error_code`, `message`, `recoverable` | Grava no Ledger; destaca erro no HUD; `Narrator` informa falha em 1 frase e sugere fallback se houver. |
| `job_cancelled` | `job_id`, `by` (`user_voice` \| `hud_button` \| `timeout`), `forced: bool` | Libera locks imediatamente; grava no Ledger; confirma cancelamento se pedido por voz. |

---

## 2. Exemplo Concreto de `config/teams.yaml`

Arquivo versionável no repositório (**zero segredos** — credenciais ficam em `.env` ou keyring do Windows e são referenciadas via `${ENV_VAR}` em `config/endpoints.yaml`).

```yaml
# config/teams.yaml — Roteamento de Equipas e Adapters do Jarvis 3.0
version: 1

defaults:
  notify: "voice+hud"           # hud_only | voice+hud | silent_until_asked
  cancel_grace_s: 5
  healthcheck_on_start: true

teams:
  # 1. Especialista de código local (Google-first + fallback Cursor)
  code_repo:
    enabled: true
    adapter: "code_agent"
    primary_backend: "antigravity"
    fallback_backend: "cursor"
    auto_fallback_on:
      - "backend_unavailable"
      - "auth_error"
      - "sdk_not_installed"
    modes:
      ask:
        risk_level: 0
        read_only: true
        timeout_s: 120
      plan:
        risk_level: 0
        read_only: true
        timeout_s: 240
      edit:
        risk_level: 1           # exige confirmação por voz (Nível 1)
        read_only: false
        workspace_lock: "exclusive"
        timeout_s: 600
    backends:
      antigravity:
        transport: "sdk_python" # google-antigravity (LocalAgentConfig / CapabilitiesConfig)
        stream_thoughts: true   # alimenta job_progress no HUD
        cli_fallback_bin: "agy" # opcional quando agy estiver no PATH
      cursor:
        transport: "cli_subprocess"
        command: "powershell.exe"
        script_path: "${CURSOR_AGENT_PS1:-C:/Users/Rodrigo Bergenthal/AppData/Local/cursor-agent/agent.ps1}"
        ask_model: "composer-2.5-fast"
    notify: "voice+hud"

  # 2. Construção de apps / projetos completos (Equipas externas)
  build_app:
    enabled: true               # ativado no P1 assim que endpoints forem preenchidos
    primary: "hermes_squad"
    secondary: "openbot_builder"
    failover_when_unhealthy: true
    risk_level: 1               # confirmação por voz antes de iniciar build
    workspace_lock: "exclusive"
    timeout_s: 1800
    notify: "voice+hud"

  # 3. Leitura, resumo e síntese de documentos longos
  read_docs:
    enabled: true
    primary: "docs_bot"
    fallback: "google_file_api" # usa Gemini File API / Context Cache quando configurado
    risk_level: 0
    workspace_lock: "none"
    timeout_s: 300
    notify: "voice+hud"

  # 4. Automação residencial (stack confirmado em DECISOES_ABERTAS.md)
  home_automation:
    enabled: false              # habilitar no P2 após decisão Google Home vs Home Assistant
    primary: "home_bot"
    provider: "tbd"             # google_home | home_assistant
    risk_level: 0               # ações de segurança (fechadura/alarme) sobem para Nível 1/2
    workspace_lock: "none"
    timeout_s: 20
    notify: "voice+hud"

  # 5. Compute elástico remoto na conta Google AI Pro (SLOT RESERVADO NO P0)
  remote_compute:
    enabled: false              # P0 = slot reservado no contrato; build no P1/P2
    primary: "colab"
    job_type: "remote_notebook"
    artifact_bridge: "google_drive"
    drive_folder: "Jarvis3/colab_jobs"
    risk_level: 1               # só roda por pedido explícito ("roda isso no Colab")
    workspace_lock: "none"
    timeout_s: 3600
    notify: "voice+hud"

# Adapters core do host/container que obedecem ao mesmo BaseAdapter
core_adapters:
  web_research:
    enabled: true
    transport: "in_process_async"
    use_google_grounding: true
    risk_level: 0
    timeout_s: 90
  agent_desktop:
    enabled: true
    transport: "cli_subprocess"
    ptbr_pipeline: true
    resource_lock: "desktop_ui"
    risk_level: 0               # ações destrutivas sobem para Nível 1/2
    timeout_s: 60
  browser_control:
    enabled: true               # P1: mover para container Docker local
    transport: "container_rpc"
    ptbr_pipeline: true
    resource_lock: "browser_profile"
    risk_level: 0
    timeout_s: 120
```

---

## 3. Configuração de Endpoints — Hermes, OpenBot e Bots Externos

Para evitar que a orquestração de equipas fique abstrata, cada membro referenciado em `config/teams.yaml` (`hermes_squad`, `openbot_builder`, `docs_bot`, `home_bot`) aponta para uma entrada concreta em `config/endpoints.yaml`.

### 3.1 `config/endpoints.yaml` (Exemplo Concreto)

```yaml
# config/endpoints.yaml — Transportes, Auth, Timeouts e Healthcheck
# Segredos NUNCA são gravados aqui; use ${ENV_VAR} (carregado de .env / Windows Keyring).
version: 1

endpoints:
  hermes_squad:
    transport: "http_rest"               # http_rest | websocket | cli_subprocess
    base_url: "http://127.0.0.1:8081"    # ou host/porta do serviço Hermes
    routes:
      start: "POST /v1/jobs"
      status: "GET /v1/jobs/{external_ref}"
      events_sse: "GET /v1/jobs/{external_ref}/events"   # opcional; se ausente usa polling
      cancel: "POST /v1/jobs/{external_ref}/cancel"
      result: "GET /v1/jobs/{external_ref}/result"
    auth:
      type: "bearer"                     # none | bearer | api_key_header
      token_env: "HERMES_API_TOKEN"
    timeouts:
      connect_s: 5
      request_s: 15
      first_event_s: 30
      hard_job_s: 1800
      cancel_grace_s: 10
    polling:
      interval_s: 3                      # usado apenas se events_sse não estiver disponível
      backoff_max_s: 15
    healthcheck:
      path: "GET /health"
      timeout_s: 3
      interval_s: 60
      unhealthy_after_failures: 2

  openbot_builder:
    transport: "websocket"               # exemplo de streaming bidirecional WS
    ws_url: "ws://127.0.0.1:8090/v1/stream"
    auth:
      type: "api_key_header"
      header_name: "X-OpenBot-Key"
      token_env: "OPENBOT_API_KEY"
    timeouts:
      connect_s: 5
      heartbeat_s: 20
      hard_job_s: 1800
      cancel_grace_s: 10
    healthcheck:
      http_fallback_url: "http://127.0.0.1:8090/health"
      timeout_s: 3
      interval_s: 60
      unhealthy_after_failures: 2

  docs_bot:
    transport: "cli_subprocess"          # exemplo de bot local via CLI ou container exec
    command: "python"
    args: ["-m", "jarvis3_workers.docs_bot", "--stdio-json"]
    auth:
      type: "none"
    timeouts:
      first_event_s: 15
      hard_job_s: 300
      cancel_grace_s: 5
    healthcheck:
      command: ["python", "-m", "jarvis3_workers.docs_bot", "--health"]
      timeout_s: 5

  home_bot:
    transport: "http_rest"
    base_url: "http://homeassistant.local:8123"   # placeholder até fechar DECISOES_ABERTAS.md
    auth:
      type: "bearer"
      token_env: "HOME_AUTOMATION_TOKEN"
    timeouts:
      connect_s: 3
      request_s: 10
      hard_job_s: 20
      cancel_grace_s: 3
    healthcheck:
      path: "GET /api/"
      timeout_s: 3
      interval_s: 120
      unhealthy_after_failures: 3
```

### 3.2 Contrato HTTP/JSON Mínimo Esperado de Hermes / OpenBot

Para conectar um serviço HTTP existente (ou criar um shim fino em torno de Hermes/OpenBot), bastam 4 rotas simples:

1. **`POST /v1/jobs`** (disparo não-bloqueante):
   - Request: `{"job_id": "...", "intent": "build_app", "prompt": "...", "workspace_path": "...", "metadata": {}}`
   - Response (`202 Accepted`): `{"external_ref": "run_123", "status": "started"}`
2. **`GET /v1/jobs/{external_ref}`** (status leve):
   - Response (`200 OK`): `{"status": "running|done|failed|cancelled", "phase": "scaffolding", "progress_pct": 45, "message": "Instalando dependências"}`
3. **`POST /v1/jobs/{external_ref}/cancel`**:
   - Response (`200 OK` ou `202 Accepted`): `{"cancelled": true}`
4. **`GET /v1/jobs/{external_ref}/result`**:
   - Response (`200 OK`): `{"outcome_status": "done|failed|unverified", "summary": "...", "details": "...", "artifacts": [{"kind": "file", "label": "...", "uri": "..."}]}`
5. **`GET /health`**:
   - Response (`200 OK`): `{"ok": true, "version": "..."}`

> **Nota sobre segredos:** `.env` fica no `.gitignore` e nunca entra no Google Drive. No Windows, a recomendação para tokens OAuth Google e chaves de API é o **Windows Credential Manager (`keyring`)**, com `.env` como fallback local de desenvolvimento.

---

## 4. Regras de Concorrência, Locks e Cancelamento

### 4.1 Matriz de Concorrência (Paralelo Permitido vs Fila Obrigatória)

O `JobRuntime` aplica locks por **recurso lógico** (`jobs/locks.py`), não um lock global — garantindo que a voz e tarefas independentes nunca travem umas às outras:

| Job A (em execução) | Job B (novo pedido) | Regra | Motivo |
| --- | --- | :---: | --- |
| Qualquer job longo | **Conversa Companion / "como vai?" / `recall_memory`** | **Paralelo livre** | Voz nunca bloqueia. |
| `code_repo (edit)` no **Repo X** | `code_repo (edit)` ou `build_app` no **Repo X** | **Fila obrigatória (`QUEUED`)** | Evita corrupção de arquivos e conflitos de git no mesmo workspace. |
| `code_repo (edit)` no **Repo X** | `code_repo (edit)` no **Repo Y** | **Paralelo permitido** | Workspaces distintos (`workspace_id` diferente). |
| `code_repo (edit)` no **Repo X** | `code_repo (ask/plan)` no **Repo X** | **Fila recomendada (ou aviso)** | Evita ler árvore em estado intermediário durante edição ativa. |
| `code_repo (ask/plan)` no **Repo X** | `code_repo (ask/plan)` no **Repo X** | **Paralelo permitido** | Ambas operações são read-only (`read_only: true`). |
| `code_repo` / `build_app` | `web_research` / `read_docs` / `colab` | **Paralelo permitido** | Recursos independentes. |
| `agent_desktop` | `agent_desktop` | **Fila obrigatória (`desktop_ui`)** | Apenas um controlador de foco/mouse/teclado por vez. |
| `browser_control` (perfil P) | `browser_control` (perfil P) | **Fila obrigatória (`browser_profile:P`)** | Evita corrupção/lock do perfil Playwright. |
| `colab` (job remoto) | Qualquer job local | **Paralelo permitido** | Executa fora do host da voz. |

- **Limites globais configuráveis (`config/settings.yaml`):**
  - `max_concurrent_jobs_total: 4` (evita saturar RAM/rede do PC da voz).
  - `max_queued_per_workspace: 3` (se passar disso, informa o Rodrigo em vez de empilhar silenciosamente).

### 4.2 Política de Cancelamento Real (Voz e HUD)

Quando o Rodrigo diz *"cancela o build"* / *"para o agente de código"* ou clica em **Cancelar** no HUD:

1. **Resolução do alvo:**
   - Se há apenas 1 job ativo → cancela direto.
   - Se há múltiplos jobs ativos e o pedido foi ambíguo ("cancela") → retorna `outcome.ask` listando os 2–3 jobs ativos ("Qual você quer cancelar: o agente de código ou a pesquisa?").
2. **Sequência de encerramento:**
   - `t = 0`: `JobRuntime` marca estado `CANCELLING` e chama `adapter.cancel(handle)`.
   - **Adapters `sdk_python` (`antigravity`):** cancela a `asyncio.Task` / token de cancelamento do SDK.
   - **Adapters `cli_subprocess` (`cursor`, `docs_bot`):** envia sinal de término cooperativo; após `cancel_grace_s` (ex.: `5 s`), mata a árvore inteira de processos no Windows (`taskkill /PID <pid> /T /F`) para não deixar processos filhos órfãos.
   - **Adapters `http_rest` / `websocket` (Hermes/OpenBot):** envia `POST /cancel` (ou frame WS `cancel`) e fecha o stream local após `cancel_grace_s`.
   - **Containers Docker (`browser_control`):** chama cancel RPC; se travar, `docker stop -t 5` no container do job.
   - **Slot `colab`:** cancela o polling local e marca o job remoto como abandonado/cancelado no Ledger.
3. **Pós-cancelamento:**
   - Libera imediatamente os locks (`workspace_id`, `desktop_ui`, `browser_profile`) para destravar o próximo item da fila.
   - Grava `job_cancelled` no Ledger e confirma em 1 frase curta se foi pedido por voz.

### 4.3 Política de Notificação e Garantia de Nudge Único

- `hud_only`: atualiza apenas o `jobs_panel` e `content_panel` do HUD; o Jarvis só fala se perguntado.
- `voice+hud` (padrão): atualiza o HUD imediatamente e enfileira **1 único aviso** no `Narrator`.
  - Se o Live estiver em `tool_call` aberto ou `SPEAKING`, o aviso aguarda a próxima janela ociosa.
  - Se o Rodrigo perguntar *"terminou?"* antes da janela ociosa, a resposta imediata consome o resultado e marca `announced = True`, cancelando o nudge pendente.
- `silent_until_asked`: grava no Ledger e guarda resultado para consulta explícita (útil para tarefas silenciosas de manutenção ou sync em background).
