# Jarvis 3.0 — Arquitetura do Núcleo B

**Data:** 2026-11-21  
**Decisão arquitetural travada:** **Opção B** — núcleo 3.0 novo (`jarvis3/`) + portar e melhorar peças selecionadas do 2.0 (ver matriz em [`docs/JARVIS_3.0_AUDITORIA_2.0.md`](JARVIS_3.0_AUDITORIA_2.0.md)).  
**Escopo deste documento:** desenho técnico de componentes, árvore de pastas sem código e especificação concreta dos mecanismos do Núcleo B. Contratos detalhados de adapters e configuração de equipas estão em [`docs/JARVIS_3.0_CONTRATO_EQUIPES.md`](JARVIS_3.0_CONTRATO_EQUIPES.md).

---

## 1. Princípios Inegociáveis do Núcleo B

Derivados diretamente das falhas medidas no 2.0 (`docs/JARVIS_3.0_AUDITORIA_2.0.md`, §4):

1. **Voz nunca bloqueia em tool longa:** o loop `_receive_audio()` do Gemini Live nunca aguarda execução pesada. Qualquer job longo retorna `status=started, job_id=...` em **< 200 ms**; a conversa continua livre.
2. **Proibido injetar fala com `tool_call` aberto:** nenhum componente chama `send_client_content` enquanto houver `tool_call` sem `tool_response`. Nudge de conclusão só entra em janela ociosa entre turnos.
3. **Um único contrato de execução:** tools locais, containers locais, equipas externas (Hermes/OpenBot), `code_agent` e o slot remoto `colab` implementam o mesmo ciclo `start / status / cancel / result`.
4. **Estado durável fora da memória volátil do Live:** reconexões e sockets *half-dead* são tratados como evento normal via **Session Ledger** append-only.
5. **Barge-in de primeira classe:** headset como perfil padrão de desenvolvimento (alvo `< 200 ms`), speakers conservador com `EchoGuard` calibrado, hotkey imediata e comando local "para".
6. **Escrita pt-BR única:** nenhuma tool usa digitação ASCII cega (`pyautogui.typewrite`). Tudo passa por `ptbr/` (normalizar NFC → entrega Unicode/clipboard).
7. **UI desacoplada e enxuta:** HUD mínimo sem avatar 3D em CPU e sem `dashboard/` phone no P0. Comunicação estrita por barramento de eventos tipados (zero leitura de widget fora da thread Qt).
8. **Google AI Pro como plataforma:** Live, Grounding, AI Studio (prompts versionados), Drive (memória fria/artefatos) e slot `colab` previstos na arquitetura desde o dia 1, ativados por prioridade sem forçar tudo no P0.

---

## 2. Diagrama de Componentes do Núcleo B

### 2.1 Visão Estrutural (Mermaid)

```mermaid
flowchart TB
    subgraph HOST["Host Windows (Processo Principal — Núcleo B)"]
        direction TB
        CFG["config/<br/>YAML equipas, perfis áudio, .env/keyring"]
        BUS(("EventBus<br/>Tipado / Thread-Safe"))

        subgraph VOICE["voice/ — Voice Host"]
            MIC["Audio I/O + Perfis<br/>Headset / Speakers"]
            BARGE["Barge-in 3 Camadas<br/>Local 'para' + EchoGuard + Hotkey"]
            LIVE["Gemini Live Client<br/>Resumption + Stall Watchdog"]
        end

        subgraph BRAIN["orchestrator/ — Cérebro Único"]
            MODE["Intent Router<br/>Companion vs Foreman"]
            CONF["Policy Gate Unificado<br/>Nível 0 / Voz / Botão HUD"]
            NARR["Narrator & Nudge Único<br/>Fala só entre turnos seguros"]
        end

        subgraph RUNTIME["jobs/ — Job Runtime"]
            QUEUE["Dispatcher + Workspace Locks"]
            REG["Adapter & Team Registry"]
            CANCEL["Cancelamento Cooperativo/Forçado"]
        end

        subgraph STATE["Persistência & Suporte"]
            LEDGER["ledger/<br/>Session Ledger Append-Only"]
            MEM["memory/<br/>Quente Local + Sync Drive"]
            PTBR["ptbr/<br/>Normalizador NFC + Clipboard/Unicode"]
            TEL["telemetry/<br/>Métricas Locais JSONL"]
        end

        HUD["hud/ — HUD 3.0 Mínimo (Thread Qt)<br/>Estado Voz | Projeto Ativo | Fila Jobs | ConfirmBanner"]
    end

    subgraph EXEC["Camada de Execução (Contrato Único: start/status/cancel/result)"]
        direction LR
        LOCAL["adapters/ Locais<br/>code_agent (antigravity/cursor)<br/>web_research | agent_desktop<br/>project_context | file_controller"]
        CONT["Workers Container (Docker)<br/>browser_control (Playwright)<br/>file_processor pesado"]
        TEAMS["Equipas Externas<br/>Hermes | OpenBot<br/>docs_bot | home_bot"]
        GOOGLE["google/ — Plataforma AI Pro<br/>Live | Grounding | OAuth+Drive<br/>Slot Colab (remote_notebook)"]
    end

    MIC <--> BARGE <--> LIVE
    LIVE <--> MODE
    MODE --> CONF --> QUEUE
    QUEUE --> REG
    REG --> LOCAL
    REG --> CONT
    REG --> TEAMS
    REG --> GOOGLE

    LOCAL -.-> PTBR
    CONT -.-> PTBR

    LIVE --> BUS
    MODE --> BUS
    QUEUE --> BUS
    BUS --> LEDGER
    BUS --> HUD
    BUS --> NARR --> LIVE
    BUS --> TEL
    HUD -- "Botão Confirm / Cancel / Mute" --> BUS
    MEM <--> GOOGLE
    CFG -.-> VOICE
    CFG -.-> REG
```

### 2.2 Fluxo em Tempo Real (ASCII — Separação Voz vs Job)

```text
Usuário (Voz / Hotkey)
   │
   ▼
[voice/] AudioIn ──► Barge-in (Local "para" / EchoGuard / Hotkey)
   │                    └─ se cortar: drena playback (<=50ms) + cancel_turn()
   ▼
[voice/] Gemini Live (receive loop SEMPRE livre)
   │   ▲
   │   │ (só entre turnos, sem tool_call aberto)
   ▼   │
[orchestrator/] Companion (conversa direta) ou Foreman (delega)
   │   ▲
   │   └── Narrator (1 único nudge quando job finaliza)
   ▼
[jobs/] Job Runtime ──► retorna {status: "started", job_id} em < 200ms ao Live
   │
   ├──► [ledger/] grava job_started / job_progress / job_done (append-only)
   ├──► [hud/]    atualiza barra de jobs e projeto ativo via EventBus
   └──► [adapters/ | containers | equipas | google/colab] executam em paralelo
```

---

## 3. Skeleton da Árvore de Pastas Proposta (`jarvis3/`)

Estrutura limpa do Núcleo B (apenas esqueleto arquitetural — **sem código de produto** na Fase 2):

```text
jarvis3/
├── app.py                        # Entrypoint único: bootstrap ordenado + shutdown limpo (sem os._exit)
├── events.py                     # EventBus tipado (asyncio <-> thread Qt) + dataclasses de eventos
│
├── config/
│   ├── settings.yaml             # Preferências versionáveis (áudio, perfil barge-in, timeouts, HUD)
│   ├── teams.yaml                # Roteamento de equipas/adapters (code_repo, build_app, colab, etc.)
│   ├── endpoints.yaml            # Endpoints Hermes/OpenBot/containers (URLs, protocolos, healthcheck)
│   ├── prompts/                  # Prompts versionados exportados do Google AI Studio
│   │   ├── system_core.md        # Identidade + protocolo [UNTRUSTED CONTENT] + [VOICE]
│   │   ├── mode_companion.md     # Diretrizes de conversa/estudo/brainstorm
│   │   └── mode_foreman.md       # Diretrizes de delegação, status, confirmação e cancelamento
│   └── loader.py                 # Carregamento validado (YAML) + segredos isolados (.env / keyring)
│
├── voice/
│   ├── host.py                   # Orquestração do ciclo de vida do Voice Host
│   ├── live_client.py            # Sessão Gemini Live, resumption handle, reconexão controlada
│   ├── watchdog.py               # Stall watchdog não-bloqueante (detecta socket half-dead)
│   ├── audio_io.py               # Captura/playback em fatias <= 50 ms (base: core/audio_devices.py)
│   ├── barge_in.py               # Motor 3 camadas (comando local, EchoGuard, headset/speakers)
│   ├── echo_guard.py             # Filtro espectral evoluído de core/echo.py + gate de ruído/idioma
│   └── hotkeys.py                # Hotkeys globais (ESC interrupt, F4 mute, PTT)
│
├── orchestrator/
│   ├── router.py                 # Seleção de modo (Companion vs Foreman) e despacho de tools
│   ├── narrator.py               # Nudge único entre turnos + frase de retomada pós-reconnect
│   ├── confirm_policy.py         # Política unificada (Nível 0 / Nível 1 Voz / Nível 2 Botão HUD)
│   └── outcome.py                # Contrato done/unverified/failed/started/ask + <<<UNTRUSTED>>>
│
├── jobs/
│   ├── contracts.py              # Interfaces BaseAdapter, JobSpec, JobHandle, JobEvent, JobResult
│   ├── runtime.py                # Fila assíncrona, despacho < 200ms, timeout e cancelamento real
│   ├── locks.py                  # Locks por workspace_id, desktop_ui e browser_profile
│   └── registry.py               # Descoberta lazy de adapters/equipas a partir de teams.yaml
│
├── ledger/
│   ├── store.py                  # Session Ledger append-only (JSONL + fsync em eventos críticos)
│   ├── models.py                 # Eventos tipados + flags awaiting_speak / awaiting_user
│   └── recovery.py               # Reconstrução determinística de contexto pós-reconnect (sem regex)
│
├── memory/
│   ├── hot_store.py              # Memória longa local quente + orçamento de prompt (ex-memory_manager)
│   ├── projects.py               # Registro de projetos/aliases com threading.Lock (ex-project_context)
│   └── drive_sync.py             # Sync assíncrono de memória fria/artefatos com Google Drive
│
├── ptbr/
│   ├── normalizer.py             # Normalização NFC, acentuação/cedilha e limpeza de texto pt-BR
│   └── injector.py               # Entrega via clipboard (preservando conteúdo anterior) / Unicode
│
├── hud/
│   ├── main_window.py            # Janela PyQt6 mínima (sem avatar 3D CPU, sem SYS MONITOR decorativo)
│   ├── bridge.py                 # Ponte pura EventBus -> pyqtSignal (zero acesso cross-thread)
│   ├── widgets/
│   │   ├── voice_bar.py          # Estado voz, nível áudio, botão Mute/Interrupt, perfil Headset/Speakers
│   │   ├── project_badge.py      # Projeto ativo + saúde da sessão Live (último reconnect/falha)
│   │   ├── jobs_panel.py         # Lista viva de jobs (status, tempo, botão Cancelar)
│   │   ├── content_panel.py      # Leitura de planos, diffs e resultados web_research
│   │   ├── confirm_banner.py     # Barreira humana Nível 2 (fora do alcance do LLM)
│   │   └── settings_drawer.py    # Só essencial: mic/saída, barge-in, Google OAuth, equipas
│   └── input_bar.py              # Input texto + drop de arquivo (sem animação 25 FPS)
│
├── adapters/
│   ├── code_agent/
│   │   ├── adapter.py            # Contrato único ask/plan/edit + confirm + workspace lock
│   │   ├── backend_antigravity.py # Preferido: Antigravity Python SDK (google-antigravity) / CLI agy
│   │   └── backend_cursor.py     # Fallback portado do 2.0: Cursor CLI (agent.ps1) via Popen cancelável
│   ├── web_research/             # Fundido (web_research + web_search compare + Grounding + anti-SSRF)
│   ├── agent_desktop/            # Portado do 2.0 + pipeline ptbr/ + lock em estado
│   ├── browser_control/          # Cliente RPC para worker Playwright em container Docker (P1)
│   ├── local_os/                 # Utilitários enxutos: file_controller, open_app, computer_settings OS, screen
│   └── teams/
│       ├── http_adapter.py       # Conector genérico HTTP/SSE para Hermes / OpenBot / bots
│       ├── ws_adapter.py         # Conector WebSocket para streaming bidirecional
│       ├── cli_adapter.py        # Conector CLI subprocess cancelável
│       └── colab_slot.py         # Slot reservado remote_notebook (P0 placeholder; build P1/P2)
│
├── google/
│   ├── auth.py                   # OAuth 2.0 único (escopos mínimos opt-in, tokens no keyring)
│   ├── gateway.py                # Cliente Gemini API (Pro/Flash, Grounding, File API, Context Cache)
│   ├── drive.py                  # Leitura/escrita de memória fria, research packs e ponte Colab
│   └── workspace/                # Conectores opt-in P1/P2 (calendar, gmail, docs, home)
│
├── telemetry/
│   └── local_metrics.py          # Métricas locais JSONL (duração job, reconnects/h, latência barge-in)
│
└── tests/
    ├── test_job_runtime.py       # Smoke tests: start/status/cancel, lock workspace, nudge único
    ├── test_ledger_recovery.py   # Smoke tests: reconnect + awaiting_speak + frase de retomada
    ├── test_ptbr_pipeline.py     # Smoke tests: acentos, cedilha, preservação de clipboard
    └── test_code_agent_contract.py # Contrato agnóstico (mock antigravity + cursor)
```

---

## 4. Especificação dos Mecanismos Concretos

### 4.1 Voice Host + Gemini Live (Resumption & Stall Watchdog)

Resolve diretamente o bloqueio de `_receive_audio()` e sockets *half-dead* documentados na Auditoria (§4.1 e §4.2).

- **Separação de corrotinas:**
  - `audio_in_loop`: captura PCM em chunks de **20 ms** (16 kHz mono), passa pelo `BargeInEngine` e só envia ao Live quando permitido pelo estado do canal.
  - `live_receive_loop`: **nunca** executa lógica pesada. Ao receber `tool_call`, despacha para `Orchestrator.handle_tool_call()` via `asyncio.create_task()` ou despacho síncrono `< 200 ms` que retorna imediatamente `{status: "started", job_id: "..."}` e envia o `tool_response` antes de voltar a ler frames.
  - `audio_out_loop`: consome buffer de playback em fatias de **≤ 50 ms** (verificáveis para corte imediato no barge-in).
- **Regra dura de `tool_call` aberto (`inflight_tool_calls > 0`):**
  - `live_client.py` mantém contador atômico `inflight_tool_calls`.
  - Qualquer tentativa de `send_client_content` (ex.: nudge de job concluído) enquanto `inflight_tool_calls > 0` **ou** `state == SPEAKING` é bloqueada e retida na fila `pending_nudges` do `Narrator`, drenada apenas quando `inflight_tool_calls == 0` e `state == LISTENING`.
- **Resumption & Stall Watchdog não-bloqueante:**
  - `live_receive_loop` atualiza `last_rx_monotonic` a cada frame recebido do servidor.
  - `watchdog.py` roda em tarefa paralela: se houver atividade enviada (`awaiting_model_reply == True`) e `now - last_rx_monotonic > STALL_TIMEOUT_S` (padrão configurável `35 s` — menor que os `75 s` do 2.0 porque nenhuma tool longa fica presa no Live), emite evento `live_stalled`, força fechamento limpo do socket e dispara reconexão.
  - Na reconexão: tenta primeiro `session_resumption_update` handle válido; se o servidor rejeitar, consulta `ledger/recovery.py` para injetar o contexto mínimo determinístico e dispara a frase de retomada.
- **Encerramento limpo:**
  - Proibido `os._exit(0)`. Shutdown cancela tarefas `asyncio` com `gather(..., return_exceptions=True)`, encerra workers filhos via `JobRuntime.cancel_all()`, faz `flush/fsync` no Ledger e fecha o Qt com `app.quit()`.

---

### 4.2 Barge-in em 3 Camadas

Resolve a ausência de barge-in por voz e as transcrições fantasma de ruído do 2.0 (Auditoria §4.3).

| Camada | Mecanismo | Latência Alvo | Quando Atua |
| --- | --- | :---: | --- |
| **Camada 1 — Corte Imediato** | **Hotkey global** (`ESC` interrompe fala; `F4` mute) + **detector local de comando curto** ("para", "chega", "silêncio") em buffer rolling local quando em modo ativo. | **< 80 ms** (hotkey) / **< 200 ms** (comando) | Sempre ativa em qualquer perfil. Drena a fila de playback em fatias `≤ 50 ms`, envia sinal de interrupção ao turno Live, marca `jarvis_spoke(interrupted=True)` no Ledger e limpa nudges pendentes. |
| **Camada 2 — `EchoGuard` + Filtro de Ruído** | Evolução de `core/echo.py` (subtração/comparação espectral por bandas entre áudio de referência do playback e entrada do microfone) + VAD com limiar mínimo de energia/duração (`min_speech_ms`) + filtro básico de script/idioma para descartar transcrições fantasma fora de `pt`/`en` antes de gravar no Ledger. | Em linha (chunk 20 ms) | Ativa continuamente durante `SPEAKING` e janela de cauda (`tail_ms`). |
| **Camada 3 — Perfis de Microfone** | **Perfil `headset` (Default P0):** áudio de saída isolado acusticamente → envio de áudio do usuário liberado durante fala com VAD sensível; qualquer fala real acima do limiar corta playback e interrompe turno.<br>**Perfil `speakers` (Conservador, calibrado P1):** exige margem SNR maior sobre o `EchoGuard` calibrado + detecção de palavra de corte ("para") ou hotkey `ESC` para evitar auto-interrupção pelo alto-falante. | **< 200 ms** (`headset`) / conservador (`speakers`) | Selecionável no HUD (`voice_bar.py`) e persistido em `config/settings.yaml`. |

---

### 4.3 Orchestrator — Modos Companion vs Foreman

Mesmo cérebro, mesma voz e mesma personalidade; o `router.py` ajusta o comportamento pela intenção do turno, evitando o dilema do 2.0 entre "robô só de comando" e "chat que alucina ações".

| Dimensão | Modo **Companion** | Modo **Foreman** |
| --- | --- | --- |
| **Quando entra** | Conversa livre, estudo, explicações, brainstorm, revisão conceitual, perguntas gerais sem efeito colateral. | Delegação de trabalho (`code_agent`, `web_research`, `browser_control`, `agent_desktop`, equipas Hermes/OpenBot, `colab`), consulta de status ("como vai?", "terminou?"), cancelamento ("cancela"), troca de projeto. |
| **Uso de tools** | Zero ou leitura leve (`recall_memory`, `web_research` rápido). | Despacha via `JobRuntime` (`start/status/cancel/result`), respeitando `confirm_policy.py`. |
| **Comunicação** | Natural, fluida, aprofundada quando o Rodrigo pede. | Curta e objetiva: confirma o disparo em 1 frase, responde status a partir do estado real do `JobRuntime` (nunca inventa progresso), anuncia resultado **uma única vez**. |
| **Troca de modo** | Automática por turno. Um job Foreman rodando em background **não impede** o Rodrigo de conversar em modo Companion sobre outro assunto enquanto espera. | Pode ser acionado no meio de uma conversa Companion ("boa ideia, pede pro agente de código testar isso no repo"). |

- **Prompting:** mantido em `config/prompts/` (`system_core.md`, `mode_companion.md`, `mode_foreman.md`), prototipado no **Google AI Studio** e exportado para o git como artefato versionado.
- **Segurança contra prompt injection:** todo retorno de adapter/web/arquivo é encapsulado em `outcome.py` com delimitadores `<<<UNTRUSTED>>>` antes de entrar no contexto do modelo.

---

### 4.4 Job Runtime (`start` / `status` / `cancel` / `result`)

Substitui a execução síncrona em `main.py` e o `subprocess.run` sem cancelamento do 2.0 (Auditoria §4.1).

- **Ciclo de vida de um Job:**
  `QUEUED` → `AWAITING_CONFIRM` (se Nível 1/2) → `RUNNING` → (`DONE` | `FAILED` | `CANCELLED` | `TIMED_OUT`).
- **Operações expostas ao Orchestrator e ao HUD:**
  - `start(spec: JobSpec) -> JobHandle`: valida permissões/locks, registra `job_started` no Ledger, inicia execução assíncrona e devolve `JobHandle(job_id, status="started")` em `< 200 ms`.
  - `status(job_id | "all") -> list[JobSnapshot]`: leitura direta de estado em memória (`phase`, `elapsed_s`, `last_message`, `workspace_id`, `progress_pct`), permitindo responder "como vai?" sem acordar o worker nem bloquear a voz.
  - `cancel(job_id | "latest" | "all") -> CancelResult`: sinaliza cancelamento cooperativo ao adapter (`adapter.cancel(handle)`), aguarda `cancel_grace_s` e força encerramento da árvore de processos/container se não responder.
  - `result(job_id) -> JobResult`: devolve resumo estruturado (`outcome`, artefatos, diff/links) delimitado por `<<<UNTRUSTED>>>`.
- **Nudge Único (Idempotência de Notificação):**
  - Cada job carrega flag `announced: bool = False`.
  - Ao transitar para estado terminal (`DONE`/`FAILED`/`CANCELLED`), o `JobRuntime` publica evento no `EventBus`.
  - O HUD atualiza imediatamente. O `Narrator` agenda um único aviso falado; se o usuário já perguntou "terminou?" e recebeu a resposta antes do nudge disparar, `announced` vira `True` e o nudge pendente é descartado (nunca repete o mesmo resultado duas vezes).
- **Locks de Concorrência (`jobs/locks.py`):**
  - **Por `workspace_id` (exclusivo para escrita):** dois jobs mutantes (`edit`, `build_app`) no mesmo repositório entram em fila (`QUEUED`). Leituras (`ask`, `web_research`, `read_docs`) ou edits em *outro* repositório rodam em paralelo.
  - **Por `desktop_ui` (exclusivo):** apenas 1 job `agent_desktop` manipula foco/teclado/mouse por vez.
  - **Por `browser_profile` (exclusivo por perfil):** evita colisão de perfil Chromium/Playwright.

---

### 4.5 Session Ledger Append-Only

Substitui integralmente `memory/session_memory.py` e seus regexes frágeis (`_shaped_plan_facts`, 1 único slot `last_job`) identificados na Auditoria (§4.2).

- **Formato:** arquivo JSONL append-only por sessão (`data/ledger/YYYY-MM-DD_<session_id>.jsonl`), com rotação diária e `fsync` em eventos críticos (`job_started`, `job_done`, `disconnect`, `reconnect`).
- **Eventos obrigatórios:**
  - `user_said` (`text`, `turn_id`, `mode`)
  - `jarvis_spoke` (`text`, `turn_id`, `interrupted: bool`)
  - `job_started` (`job_id`, `adapter`, `intent`, `workspace_id`)
  - `job_progress` (`job_id`, `phase`, `summary` — apenas marcos relevantes, **nunca** dumps brutos de `agent_desktop snapshot`)
  - `job_done` / `job_failed` / `job_cancelled` (`job_id`, `outcome_status`, `short_summary`, `announced: bool`)
  - `confirm_requested` / `confirm_resolved` (`job_id`, `level`, `approved: bool`)
  - `disconnect` (`reason`: `stall` | `network` | `server_close` | `quota`)
  - `reconnect` (`resumed_handle: bool`, `restored_from_ledger: bool`)
- **Flags explícitas de controle de fluxo (derivadas deterministicamente do tail do Ledger):**
  - `awaiting_speak: bool` — `True` quando houve `user_said` ou `job_done(announced=False)` sem `jarvis_spoke` correspondente depois. Indica que o Jarvis caiu *antes* de responder.
  - `awaiting_user: bool` — `True` quando o último evento pendente é `confirm_requested` ou `outcome.ask` aguardando resposta do Rodrigo.
- **Reconstrução pós-reconnect (`ledger/recovery.py`):**
  - Lê o estado derivado do Ledger (projeto ativo, últimos 6 turnos limpos, todos os jobs `RUNNING` + jobs terminais com `announced=False`, pendências `awaiting_speak`/`awaiting_user`) e gera um bloco compacto `[SESSION RECOVERY]` (< 1.200 chars, determinístico, sem regexes ad-hoc).
- **Frase de retomada (1 frase, consciente e objetiva):**
  - Se `awaiting_speak` com job terminado: *"Reconectei — o job do código terminou enquanto a conexão caiu; quer o resumo?"*
  - Se há jobs rodando: *"Reconectei; o job de pesquisa continua rodando em segundo plano."*
  - Se `awaiting_user`: *"Reconectei — ainda estou aguardando sua confirmação para editar o arquivo."*
  - Se sessão ociosa: *"Reconectei, pode continuar."*

---

### 4.6 Pipeline pt-BR Escrita (`ptbr/`)

Resolve a perda de acentos/cedilha e lentidão medidas no 2.0 (Auditoria §4.5).

```text
Texto gerado ──► normalizer.py ──► injector.py ──► Verificação
                  (NFC + pt-BR)     (Clipboard/Unicode)
```

1. **Normalização (`ptbr/normalizer.py`):**
   - Converte para Unicode **NFC** (evita caracteres compostos quebrados em controles Windows).
   - Corrige artefatos comuns de STT/LLM quando aplicável (espaçamento antes de pontuação, quebras de linha `\r\n` vs `\n` conforme destino).
   - Sanitiza caracteres de controle inválidos antes de enviar ao destino.
2. **Entrega (`ptbr/injector.py`):**
   - **Desktop (`agent_desktop`, `open_app`):** sob lock de clipboard, salva conteúdo atual do clipboard Windows → grava texto UTF-16 no clipboard → envia `Ctrl+V` atômico → aguarda curto settling (`30–60 ms`) → restaura clipboard original. Alternativa direta via Win32 `SendInput` (`KEYEVENTF_UNICODE`) para campos que bloqueiam `Ctrl+V`. **Proibido** `pyautogui.typewrite` / `pyautogui.write`.
   - **Browser (`browser_control`):** usa `locator.fill(text)` (atômico e Unicode nativo em Playwright) em vez de `el.type(delay=50)`, com fallback para inserção via clipboard quando o site bloqueia `fill`.
3. **Verificação:** quando o controle suporta leitura (`get_value` / `input_value`), valida se o texto final bate com o normalizado; caso contrário, retorna `outcome.unverified` em vez de mentir `done`.

---

### 4.7 Política de Confirmação Unificada (`orchestrator/confirm_policy.py`)

Unifica `core/voice_confirm.py` e `core/confirm.py` do 2.0 em uma única matriz determinística aplicada **no Runtime** (nunca confiada apenas ao prompt):

| Nível | Escopo / Exemplos | Mecanismo de Aprovação | Pode ser aprovado só pelo LLM? |
| :---: | --- | --- | :---: |
| **Nível 0 — Baixo Risco** | Leitura (`code_agent ask/plan`, `web_research`, `read_docs`), consulta de status, navegação sem submit, clique/foco não-destrutivo. | Executa direto. | Sim (autônomo) |
| **Nível 1 — Mutante / Reversível** | `code_agent edit`, mover/deletar para lixeira (`send2trash`), enviar formulário/mensagem, disparar build externo (`build_app`), rodar job remoto (`colab`). | **Confirmação por voz** (`sim` / `pode` / `autorizo`) vinculada ao `job_id` específico, com TTL de `45 s`. Cancelada automaticamente se o usuário mudar de assunto ou disser "não"/"cancela". | Não — exige turno explícito do usuário registrado no Ledger |
| **Nível 2 — Destrutivo OS / Irreversível** | `shutdown`, `restart`, `toggle_wifi`, exclusão permanente fora da lixeira, ações críticas de segurança/auth. | **Botão explícito no HUD (`ConfirmBanner`)**, fora do alcance do modelo. A voz apenas avisa que o botão está aguardando clique. | Nunca |

---

### 4.8 Isolamento UI ↔ Runtime e HUD 3.0 Mínimo

Resolve os bugs de threading Qt e o peso de 7.505 linhas do `ui.py` (Auditoria §4.4 e §6):

- **Regras de threading:**
  - Thread 1: **Qt Main Thread** (`hud/`). Única thread autorizada a criar/ler/atualizar widgets.
  - Thread 2: **Asyncio Runtime Thread** (`voice/`, `orchestrator/`, `jobs/`, `ledger/`).
  - Comunicação 100% via `events.py` → `hud/bridge.py` (`pyqtSignal` enfileirado automaticamente pela fila de eventos do Qt).
  - **Proibições formais:** zero `QApplication.processEvents()`, zero `QTimer.singleShot` dentro de `threading.Thread`, zero leitura direta de atributos Qt fora da main thread, zero `tkinter` em qualquer adapter.
- **Escopo travado do HUD 3.0 no P0:**
  - **Inclui:** estado de voz + nível de áudio vetorial leve, botão Mute/Interrupt, seletor `Headset`/`Speakers`, badge de **Projeto Ativo**, saúde da sessão Live (último reconnect/erro), **Painel de Jobs ativos** (com botão Cancelar), `ConfirmBanner` (Nível 2), painel de conteúdo (diffs/planos/pesquisa), input texto + drop simples e settings essenciais.
  - **Fora do P0 (travado):** Avatar 3D em CPU (`core/avatar*.py`) e `dashboard/` phone (adiados para P2 apenas se demandados).

---

### 4.9 Telemetry Local Simples (`telemetry/local_metrics.py`)

Instrumentação leve 100% local (sem envio externo) gravada em `data/telemetry/metrics.jsonl` para guiar decisões do P1:

| Métrica | Como é Medida | Uso Prático |
| --- | --- | --- |
| `job_duration_ms` | Timestamp `job_started` → estado terminal, por `adapter` e `backend` | Comparar latência real `antigravity` vs `cursor`, `web_research` com/sem grounding. |
| `live_reconnects_per_hour` | Contagem de eventos `disconnect`/`reconnect` por janela de 60 min + motivo (`stall`, `network`, `quota`) | Detectar regressões de estabilidade da sessão Live. |
| `barge_in_latency_ms` | Diferença entre detecção de corte (hotkey / VAD / "para") e drenagem efetiva do buffer de áudio | Validar meta P0 `< 200 ms` no perfil Headset. |
| `job_outcome_counts` | Contagem por `done` / `failed` / `cancelled` / `timed_out` / `unverified` | Identificar adapters frágeis ou timeouts mal calibrados. |
| `ptbr_fallback_rate` | Quantas vezes `injector.py` precisou cair do método primário para fallback | Garantir qualidade da escrita pt-BR no dia a dia. |

---

### 4.10 Reserva Explícita de Slots: `code_agent`, `colab` e Plataforma Google AI Pro

#### Slot `code_agent` (Google-first com fallback provado)
- O cérebro (`orchestrator/`) **nunca** conhece "Cursor" ou "Antigravity" diretamente — apenas chama o contrato `code_agent` (`mode: ask | plan | edit`, `workspace_id`, `prompt`).
- **Backend preferido (`antigravity`):** integra via **Antigravity Python SDK (`google-antigravity`)** em `asyncio` nativo — suporta modo read-only nativo para `ask`/`plan`, `CapabilitiesConfig()` controlado para `edit` e streaming nativo de `thoughts`/`tool_calls` diretamente para eventos `job_progress` no HUD.
- **Backend fallback (`cursor`):** portado de `actions/cursor_agent.py` (usando `agent.ps1`, já instalado na máquina Windows), refatorado para `asyncio.create_subprocess_exec` cancelável + lock por workspace.
- **Estado factual da máquina (2026-11-21):** `agent.ps1` já está presente; `agy` e `docker` ainda não estão no PATH. Se o smoke test de auth/setup do `google-antigravity` apresentar atrito no P0, o sistema opera no P0 com `cursor` atrás do **mesmo contrato `code_agent`**, trocando apenas a configuração de `backend` em `config/teams.yaml` para `antigravity` no P1 — zero refatoração no núcleo.

#### Slot `colab` (Compute Remoto Elástico — Reserva P0)
- Registrado no `jobs/registry.py` e em `config/teams.yaml` sob `remote_compute` com `job_type: remote_notebook` e `enabled: false` no P0.
- **Interface reservada (`adapters/teams/colab_slot.py`):** implementa `BaseAdapter` (`start`/`status`/`cancel`/`result`) usando o **Google Drive** como ponte de artefatos (envio de notebook/parâmetros → coleta de saída/URL/resumo).
- **Acionamento:** nunca automático para tarefas locais rápidas; apenas sob pedido explícito ("roda isso no Colab") ou carga pesada/GPU no P1/P2.
- **Trade-off explícito:** execução headless no Colab tradicional tem atrito de sessão/auth e timeouts de ociosidade; a reserva do slot permite plugar tanto runtime Colab quanto alternativa gerenciada sem alterar o `JobRuntime`.

#### Plataforma Google AI Pro (`google/`)
- **Live + Gateway (`google/gateway.py`):** voz em tempo real + chamadas rápidas Pro/Flash + Search Grounding + File API / Context Cache (P1).
- **AI Studio:** repositório externo de experimentação de prompts, exportando para `config/prompts/` (sem acoplamento de runtime).
- **OAuth único + Drive (`google/auth.py`, `google/drive.py`):** consentimento opt-in por domínio, tokens no keyring do Windows (nunca no git nem no Drive). Drive sincroniza memória fria, research packs e artefatos de jobs.

---

## 5. Rastreabilidade com os Critérios de Aceite

| Requisito P0 / Norte | Mecanismo Responsável no Núcleo B |
| --- | --- |
| Job longo + conversa livre | `live_receive_loop` livre + `JobRuntime.start()` `< 200 ms` + regra `inflight_tool_calls == 0` |
| "Como vai?" / "terminou?" com estado real | `JobRuntime.status()` + `Narrator` com `announced` único |
| Reconnect com retomada consciente | `watchdog.py` + `ledger/recovery.py` (`awaiting_speak`/`awaiting_user`) + frase de retomada |
| Barge-in eficaz (headset `< 200 ms`) | `voice/barge_in.py` em 3 camadas + playback em fatias `≤ 50 ms` |
| Escrita pt-BR com acentos | `ptbr/normalizer.py` + `ptbr/injector.py` (clipboard/Unicode) |
| `code_agent` Google-first + fallback | `adapters/code_agent/` (`backend_antigravity.py` + `backend_cursor.py`) atrás do mesmo contrato |
| Equipas configuráveis + slot Colab | `jobs/registry.py` + `config/teams.yaml` + `config/endpoints.yaml` + `colab_slot.py` |
