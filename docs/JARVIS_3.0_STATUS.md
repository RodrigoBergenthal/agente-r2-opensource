# Jarvis 3.0 — Status do projeto

**Atualizado:** 2026-11-30  
**Dono:** Rodrigo Bergenthal  
**Assistente:** **R2** (pacote, comando e segredos continuam `jarvis3`, `py -m jarvis3.app`, `%LOCALAPPDATA%\Jarvis3\secrets\`)  
**Decisão de arquitetura:** Opção B — núcleo novo (`jarvis3/`); `jarvis2.0/` e `Jarvis_base/` congelados  
**Testes atuais:** **403 passed** (`QT_QPA_PLATFORM=offscreen py -m pytest jarvis3/tests -q`, Python 3.13, 2026-11-30)  
**Última fatia concluída:** **Pesquisa Web Factual** — a voz fala o fato da fonte; "pesquisa" vai para `depth="deep"` (tabela §2).  
**No código e em campo (2026-11-30):** voz Charon pt-BR · saudação "Pronto, o que posso ajudar?" no start · relógio `[AGORA]` (Brasília) no prompt do Live · HUD Sair/Reiniciar · memória `profile.md` + digest de sessão · Drive/Calendar com OAuth autorizado na máquina (pasta Drive `R2`).  
**Revisão geral (2026-11-30):** defeitos e próximas atualizações em `docs/JARVIS_3.0_REVISAO_GERAL_2026-11-30.md`.  
**Sob demanda (não filar):** Island Coucou-parity · Speakers barge-in · OS utils · Gmail · Docs/Sheets · Hermes/OpenBot real · P2 Colab.  
**Critério de saída do P0 (Dia Golden Path):** **APROVADO PELO RODRIGO (8/8 por voz)** — 2026-11-21

> Cabeçalho anterior (2026-11-21, OAuth bloqueado e memória não implementada) ficou obsoleto; o histórico de cada fatia está na tabela §2.

---

## 1. Resumo executivo

O **Núcleo B (P0)** + **P1.1 (Drive)** + **P1.2 / P1.2b–d (`browser_control` + hotfixes; campo PASS)** + **P1.3 (Equipas HTTP + Mock + `docs_bot`)** + **P1.4 (Calendar opt-in; 345 testes offline) — código DONE** + **hotfix áudio TTS writer (campo PASS)** + **Dynamic Island MVP Fatia 1 (FIELD OK)** + **Island Hygiene Audit DONE (356 passed)** estão em código; higiene validada (`PyQt6` isolado em `hud/`, `playwright` isolado em `containers/browser/`, zero secrets no repo, `jarvis2.0/` intacto). **Field smoke OAuth + voz (Drive + Calendar) = BLOCKED / deferred** até `oauth_client.json` + `authorize_interactive`. **Rodrigo (2026-11-21):** Island visual aprovada (*"muito bom"*); Coucou-parity extras = **deferred / sob demanda**. Depois: OAuth smoke (creds) → P2 Colab ONLY → P3. Speakers/OS/Gmail/Hermes/island-parity = sob demanda.

- **Voz livre & Live real:** transporte `google-genai`, barge-in, `StallWatchdog`, HUD + entrypoint `jarvis3/app.py`.
- **Pilares locais:** `project_context`, `code_agent` (Antigravity→Cursor), `web_research`, `agent_desktop` (+ `open_app` / `set_value` auto-ref).
- **P0 encerrado:** Golden Path **8/8 aprovado por voz** (2026-11-21).
- **P1.1 revisada (Neon) e fechada:** cancel via JobRuntime, `filename`/`subfolder` no router, sanitize endurecido, queries Drive escapadas, OAuth no `.gitignore`. Pasta dedicada **`Jarvis 3.0/{memory,research,plans,artifacts}`**. **Smoke OAuth/voz Drive** = **BLOCKED** (com Calendar) até `oauth_client.json`.
- **P1.4 Calendar (código offline DONE):** opt-in `calendar.events` + ConfirmPolicy em `create_event`; **smoke OAuth/voz** = **BLOCKED / deferred** junto com Drive (credencial Google OAuth depois).
- **P1.2 concluída em código e testes offline:** worker Playwright/Chromium isolado em Docker (`jarvis3/containers/browser/`, bind estrito `127.0.0.1:8765`), `BrowserControlAdapter` + `BrowserRpcClient` stdlib no host (zero `playwright` fora do container), `normalize_ptbr` NFC, lock `browser_profile` e wiring completo (`teams.yaml`, prompts, router, `app.py`). Falta subir o container no Docker Desktop + smoke manual.
- **P1.3 concluída em código e testes offline:** `HttpTeamAdapter` + `HttpTeamClient` stdlib (`urllib.request` + `${ENV:-default}` + auth dinâmica), `DocsBotAdapter` (HTTP com fallback local para texto/`.md`/`.txt` bloqueando `.env`/chaves), servidor mock HTTP stdlib (`jarvis3/containers/team_mock/`, bind `127.0.0.1`), `endpoints.yaml` atualizado, tool `dispatch_team` + aliases no router e wiring em `app.py`.

### 1.1 Princípio de modularidade (futuro)

Manter o Jarvis modular por contratos (`start/status/cancel/result`) para permitir no futuro absorver módulos, incorporar fatias maiores ou migrar para uma base OSS superior sem reescrever o ecossistema pessoal (prompts, equipas, Google AI Pro, Home Assistant, memória e configs).

---

## 2. Módulos entregues por fatia (P0.1 → P0.6)

| Fatia | Módulos entregues | Testes (acumulado) |
| --- | --- | :---: |
| **P0.1** | Skeleton `jarvis3/`, `JobRuntime` (`start/status/cancel/result`, workspace lock), `SessionLedger` (append-only + recovery), `AdapterRegistry` + slots `code_agent`/`colab`, `EventBus`, `Outcome`, configs YAML, suíte de higiene | 32 |
| **P0.2** | `VoiceHost`, barge-in 3 camadas (`"para"`/`"chega"`, áudio Headset, hotkeys), `EchoGuard`, `Narrator` (anúncio único), `OrchestratorRouter` (Companion/Foreman), `StallWatchdog`, `LiveClient` (protocolo + fake) | 87 |
| **P0.3** | HUD 3.0 mínimo (`jarvis3/hud/`, PyQt6 100% thread-safe), `UiBridge`, barra de voz, painel de jobs com `Cancelar`, badge de projeto, painel de conteúdo, `ConfirmBanner` | 102 |
| **P0.4** | Pipeline pt-BR (`normalize_ptbr` + `PtBrTextInjector` preservando clipboard), `project_context` endurecido (lock em `projects.json`, sem `active_fallback` silencioso, desambiguação `outcome.ask`) | 137 |
| **P0.5a** | Endurecimento pós-revisão: `EventBus.attach_loop`, barge-in `_interrupted`, `tool_call_scope` em lote, `Narrator` pós-envio, `ConfirmPolicy`, `AdapterRegistry` `enabled`, `HudRuntimeWiring`, PTT `F8` | 166 |
| **P0.5.1** | `code_agent` real: `backend_antigravity` + `backend_cursor` (`agent.ps1`), failover automático, cancelamento real de subprocesso, `ConfirmPolicy` no `edit` | 176 |
| **P0.5.2** | `web_research` fundido (`search`, `research`, `news`, `price`, `compare`, `fetch_page`), proteção SSRF + redirect hop, cache thread-safe, circuit breaker 429, Grounding Gemini, `outcome.ask` | 199 |
| **P0.5.3** | `agent_desktop` (`AgentDesktopAdapter` sob `BaseAdapter`, `resource_lock="desktop_ui"`, bloqueios `JARVIS`/`Cursor.exe`, `ConfirmPolicy` seletivo) + `WindowsPasteDriver` Win32 (`SendInput` Ctrl+V, `restore_delay_s=0.10`, fallback pt-BR preservando clipboard) | 222 |
| **P0.6** | Transporte **Gemini Live real** (`GoogleGenAiLiveSession` com lazy-import `google-genai`, ladder de modelos em `settings.yaml`), `_mic_loop` + eventos `audio_level`, prompts pt-BR + `build_tool_declarations()` (6 tools), `LocalMetricsCollector` (JSONL diário), entrypoint `jarvis3/app.py` (`load_dotenv_file`, `JarvisApp`, CLI `--headless`/GUI) | **236** |
| **P1.1 / P1.1b** | OAuth Google (`drive.file`, secrets em `%LOCALAPPDATA%\Jarvis3\secrets\`), `DriveSyncAdapter` (`save_text`, `status`, `ensure_folders`), pasta dedicada `Jarvis 3.0/{memory,research,plans,artifacts}`, sanitização anti-secrets e escape de query Drive | **303** |
| **P1.2** | `browser_control` isolado em Docker (`jarvis3/containers/browser/`: Dockerfile, compose `127.0.0.1:8765`, FastAPI + Playwright async worker), `BrowserRpcClient` stdlib + `BrowserControlAdapter` (zero `playwright` no host, lock `browser_profile`, NFC pt-BR, `wrap_untrusted`), wiring (`teams.yaml`, prompts, router, `app.py`) + testes offline | **310** |
| **P1.3** | Equipas externas HTTP + Mock + `docs_bot`: `HttpTeamAdapter` + `HttpTeamClient` stdlib, `DocsBotAdapter` (HTTP + fallback local seguro), mock HTTP de equipas (`jarvis3/containers/team_mock/`, bind `127.0.0.1`), `endpoints.yaml` com `${ENV}`, tool `dispatch_team` + wiring (`prompts`, `router`, `app.py`) e testes offline | **319** |
| **P1.2b** | Hotfix `browser_control`: fail-fast `SELECTOR_NOT_FOUND` (6s seletor / 18s–20s hard), detecção sem bypass `BROWSER_BLOCKED_CAPTCHA`, `POST /jobs/cancel_all` + liberação lock `browser_profile` (`"para todas"`/`"cancela todas"` + `open_url` superseding), status honesto `QUEUED` no `Narrator`, prompts atualizados + 5 testes offline | **324** |
| **P1.2c** | Hotfix `browser_control` SERP & narração: `resolve_extract_selectors` (`#b_results` + 1× retry/fallback `body` para Bing `?q=`), encaminhamento `<<<UNTRUSTED source=browser>>>` no 1º nudge do `Narrator`, narração limpa de `SELECTOR_NOT_FOUND` (zero `QUEUED`/fila) + testes offline | **328** |
| **P1.2d** | Hotfix `browser_control` CAPTCHA UX: `_captcha_blocked_summary` neutro (sem *"não vou tentar contornar"*, citando `DuckDuckGo`/host + oferta de Bing `?q=` ou `web_research`), protocolo fixo em `mode_foreman.md`/`loader.py` (sempre tentar `open_url`/`fill` antes, nunca culpar/implicar recusa do utilizador) + 2 testes offline | **330** |
| **P1.4** | Google Calendar opt-in incremental: `google.yaml` (`calendar.events` só com `calendar.enabled=true`, `drive.file` + `include_granted_scopes` preservados, zero Gmail/Docs), `scopes_for_enabled_connectors` + `GoogleOAuthStore` (`missing_scopes`), `CalendarClient` v3, `CalendarSyncAdapter` (`status`, `list_events` read-only + `<<<UNTRUSTED source=calendar>>>`, `create_event` fail-closed ConfirmPolicy Nível 1, boot `degraded` sem `oauth_client.json`), wiring (`teams.yaml`, prompts, router, narrator, `app.py`) + testes offline | **345** |
| **Dynamic Island MVP (Fatia 1)** | Research (`docs/JARVIS_3.0_ISLAND_RESEARCH.md`: Coucou Swift vs Tauri + split license, 5 refs, padrões PyQt6), `MascotWidget` (`QPainter` squircle/olhos, 100% event-driven, `VoiceStateChanged`/`AudioLevelSample`), `DynamicIslandWindow` (frameless AOT `Tool` translucente top-center, `WA_ShowWithoutActivating`, jobs live + `CancelJob`, Live health line, confirm inline fail-closed com lock+timeout 1Hz, hover/expand + tail `LogAppended`), `ISLAND_STYLESHEET`, `create_hud_shell` / `launch_hud(..., mode)` + toggle `HudMainWindow` fallback + CLI `--hud-mode {island,full}` + 10 testes offscreen (`test_hud_island.py`) | **355** |
| **Island Hygiene Audit** | Auditoria read-only dos 7 alvos (`docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md`, checklist 10/10 PASS), fix determinístico do flaky `test_confirm_inline_*` (`PreciseTimer`, `delta <= 0.05`, `clock` injetável, polling limitado + novo teste determinístico), desconexão de `primaryScreenChanged` em `closeEvent`, PEP 8 `logger` em `main_window.py` | **356** |
| **Memória de Conversas** | `ConversationMemoryStore` (`jarvis3/memory/conversation.py`: `profile.md` 6 categorias, `remember`/`forget`, digest determinístico pt-BR no idle `1200s`/shutdown sem segredos, `build_memory_prompt_block` ≤900/≤420/3 digests), `DriveClient.upsert_text` + `ensure_child_folder` (`Jarvis 3.0/memory/` e `memory/sessions/`), tool `profile_memory` (`loader.py`, prompts, `router.py`, `app.py`, sync assíncrono não-bloqueante) + 6 testes offline (`test_memory_conversation.py`) | **365** |
| **Pesquisa Web Rápida + Profunda** | `WebResearchAdapter` (`jarvis3/adapters/web_research/adapter.py`: `depth="quick"` padrão com 2–3 fontes + URL + `"Quer que eu aprofunde?"` sem `fetch_page`; `depth="deep"` até 3 páginas públicas distintas via `validate_public_url`/anti-SSRF com tolerância a falha parcial e síntese concordâncias/divergências/datas/URLs em `<<<UNTRUSTED source=web>>>`), prompts/tool (`system_core.md`, `mode_companion.md`, `mode_foreman.md`, `loader.py`) obrigando `web_research` em fato atual e proibindo Hermes/OpenBot/`dispatch_team` + 8 testes offline (`test_web_research_depth.py`) | **374** |
| **Identidade R2** | Assistente agora é **R2** (tom maduro Jarvis+Alfred sem gíria jovem, título HUD/Island `"R2"` e `speaker="R2"`, wake tokens `r2`), voz **Charon** (`settings.yaml`, `live_client.py`, `app.py`), pasta Drive **R2** com rename automático in-place de `Jarvis 3.0` → `R2` (`py -m jarvis3.app` e `%LOCALAPPDATA%\Jarvis3\secrets\` intactos) + 6 novos testes (`test_r2_identity.py`, `test_hud_island.py`) | **380** |
| **Pesquisa Web Factual** | Fato concreto (nome/data/número) direto na voz em `WebResearchAdapter` (`_is_title_or_list_stub`, `_extract_fact_sentences`, fallback `quick` abrindo 1 URL pública com SSRF mantido quando snippet é só título/lista, `deep` com fatos no `voice_summary` sem `"veja o painel"`), ledger honesto (`backend="web_research:deep"` + `short_summary` não-vazio) e prompts roteando `"pesquisa"`/`"pesquisa aí"`/`"pesquisa direito"`/`"pesquisa profunda"`/`"usa todas as ferramentas"` direto para `depth="deep"` + 6 novos testes offline (`test_web_research_depth.py`) | **389** |

### 2.1 Documentação de referência (Planejamento)

| Entrega | Ficheiro |
| --- | --- |
| Auditoria do 2.0 (Fase 1) | `docs/JARVIS_3.0_AUDITORIA_2.0.md` |
| Arquitetura Núcleo B | `docs/JARVIS_3.0_ARQUITETURA.md` |
| Contrato de equipas / adapters | `docs/JARVIS_3.0_CONTRATO_EQUIPES.md` |
| Google AI Pro + containers + Colab | `docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md` |
| Mapa gap / porto 2.0 → 3.0 | `docs/JARVIS_3.0_GAP_E_PORTO.md` |
| UI / UX HUD 3.0 | `docs/JARVIS_3.0_UI_E_UX.md` |
| Higiene de código | `docs/JARVIS_3.0_HIGIENE.md` |
| Roadmap P0–P3 + Golden Path | `docs/JARVIS_3.0_ROADMAP.md` |
| Decisões abertas (fechadas) | `docs/JARVIS_3.0_DECISOES_ABERTAS.md` |
| Revisão pré-P0.5 | `docs/JARVIS_3.0_REVISAO_P0.md` |

---

## 3. Como executar o Jarvis 3.0 localmente

### 3.1 Pré-requisito de segredos (`.env`)

1. Criar o arquivo `.env` na raiz do repositório (`Jarvis 3.0/.env`) a partir de `.env.example` (este arquivo **não** vai para o git e `.env.example` **nunca** deve conter chaves reais).
2. Configurar a chave da API Gemini no `.env`:

```dotenv
GEMINI_API_KEY=sua_chave_real_aqui
```

> O loader `load_dotenv_file()` em `jarvis3/app.py` lê `.env` (respeitando variáveis já exportadas no ambiente) e recusa explicitamente carregar `.env.example`.

### 3.2 Execução (Headless ou GUI)

```powershell
cd "C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0"

# Modo headless (loop asyncio sem janela PyQt6; encerra limpo com Ctrl+C)
py -m jarvis3.app --headless

# Modo headless com hotkeys globais (ESC interrompe / F4 mute)
py -m jarvis3.app --headless --hotkeys

# Modo GUI (HUD 3.0 PyQt6 quando disponível; fallback limpo para headless se ausente)
py -m jarvis3.app
```

Opções úteis da CLI: `--data-dir <caminho>` (diretório de ledger/telemetria/cache) e `--no-mic` (desativa captura do microfone).

### 3.3 Executar a suíte de testes (`pytest`)

```powershell
cd "C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0"
$env:QT_QPA_PLATFORM="offscreen"
py -m pytest jarvis3/tests -v
```

---

## 4. Dia Golden Path (8 frases por voz) — Critério de saída do P0

> **Status:** **APROVADO PELO RODRIGO (8/8)** — sessão real Windows / Headset, 2026-11-21.  
> Hotfixes de campo na mesma sessão: barge-in/`Para`, snapshot+Cursor, seleção/clipboard, Antigravity FINISH/stall, confirm “Pode”, entrypoint `jarvis3/app.py`, `open_app` + `set_value` sem ref.

- [x] **1. Job longo + conversa livre**
- [x] **2. "Como vai?" / "Terminou?"**
- [x] **3. Cancelamento por voz**
- [x] **4. Barge-in `"para"`**
- [x] **5. Escrita pt-BR com acentos** (Bloco de Notas / `open_app` + digitar)
- [x] **6. Reconnect com retomada consciente**
- [x] **7. Troca de projeto + `code_agent` `ask`/`edit` com confirmação** (entrypoint `jarvis3/app.py`)
- [x] **8. Pesquisa web com desambiguação**

---

## 5. Fila Rodrigo (prioridade viva) — 2026-11-21

Golden Path 8/8 aprovado. **P1.1–P1.4 + P1.2b–d + áudio TTS + Dynamic Island MVP (Fatia 1 FIELD OK) + Island Hygiene Audit DONE** em código; suíte verde (**356 passed**). Ordem viva:

| # | Fase | O que | Estado |
| :---: | --- | --- | --- |
| **0** | **DOC HYGIENE** | Inventário + archive/delete de `docs/JARVIS_3.0_PROMPT_*.md` DONE e mds stale; KEEP living docs + Island research/hygiene history | **NEXT SESSION** — prompt `docs/JARVIS_3.0_PROMPT_DOC_HYGIENE.md` (sem delete sem OK Rodrigo) |
| **1** | **Dynamic Island MVP (Fatia 1) + Hygiene Audit** | Ambient companion PyQt6 em `jarvis3/hud/` + auditoria 10/10 + fix flaky `test_confirm_inline_*` | **FIELD OK + AUDIT DONE** — Coucou-parity **deferred / sob demanda** |
| **2** | **Refine/finish P1 campo** | **Field smoke** Drive + Calendar (OAuth/voz) **BLOCKED** até `oauth_client.json` + `authorize_interactive` | Depois de #0 (ou em paralelo se creds) |
| **3** | **P2: Colab real ONLY** | Só adapter `colab` real; **casa / HA deferred** | Depois de smoke PASS (#2) |
| **4** | **Dashboard extras** | Chips módulos / phone `dashboard/` isolado | Depois de #2/#3 |
| **5** | **P3 otimização** | Proativo, jobs recorrentes, telemetria — ROADMAP §P3 | Depois |

### 5.1 P1 ativo — Calendar + Drive (smoke deferred)

- [x] **P1.4 Workspace opt-in (Calendar-first) — código & testes offline DONE** — escopos incrementais (`drive.file` + `calendar.events` opt-in) + `list_events` read-only / `create_event` c/ ConfirmPolicy Nível 1 (**345 passed**).
- [ ] **Drive + Calendar OAuth smoke — BLOCKED / deferred** (códigos P1.1 e P1.4 OK) — pasta `%LOCALAPPDATA%\Jarvis3\secrets\` existe; `oauth_client.json` **ainda missing** (Rodrigo grava depois, sem fake credentials). Resume: dropar client JSON →  
  `py -c "from jarvis3.google.oauth import GoogleOAuthStore; GoogleOAuthStore().authorize_interactive(); print(GoogleOAuthStore().status())"`  
  → smoke voz Drive + Calendar. Pipeline inalterado: após **ambos PASS** → **P2 Colab ONLY**.

### 5.2 Já fechado (P1)

- [x] **P1.1 OAuth Google + Drive Sync** (`drive.file`, pasta **Jarvis 3.0/**, zero secrets) — código OK; smoke = deferred acima.
- [x] **P1.2 / P1.2b Docker + `browser_control`** — **campo PASS**.
- [x] **P1.2c Browser extract / narração limpa** — Bing **campo PASS**.
- [x] **P1.2d DDG CAPTCHA narration** — wording neutro + protocolo Foreman — **campo PASS**.
- [x] **P1.3 Equipas YAML / HTTP + Mock + `docs_bot`** (`HttpTeamAdapter`, `DocsBotAdapter`, mock HTTP `127.0.0.1`, `endpoints.yaml` com `${ENV}`, tool `dispatch_team` + testes offline).
- [x] **Áudio TTS playback writer** — `SoundDeviceAudioIO` blocking writer — **campo PASS**.

### 5.3 Sob demanda (não filar; prompts/docs mantidos)

- [ ] **Island Coucou-parity** (agent ticker, richer approve UX, etc. — após FIELD OK do MVP)
- [ ] **Gmail / Docs / Sheets opt-in** (decisão #4 incremental — só com pedido explícito)
- [ ] **Barge-in speakers** calibrado
- [ ] **Utilitários OS** (`file_controller`, etc.; `open_app` mínimo já no P0/hotfixes)
- [ ] **Hermes / OpenBot real** (API/mock já preparados; plug real só sob demanda)
- [ ] **Review áudio Neon** (opcional; não bloqueia)

### 5.4 Ponteiros pós-island / pós-smoke

- **Dynamic Island MVP (Fatia 1)** — **FIELD OK** (`island_window.py` + `mascot_widget.py`); Coucou-parity = sob demanda. **Hotfix UX:** HUD completo → Ilha via botão `Ilha` / X / `Ctrl+Shift+H` / frase `volta ilha`.
- **P2 Colab real ONLY** após smoke Drive+Calendar PASS — `docs/JARVIS_3.0_ROADMAP.md` §P2; casa/HA deferred.
- **Phone `dashboard/` / chips** — sob pedido.
- **P3** — otimização & escala (ROADMAP).

---

*Documento vivo — Island MVP FIELD OK + hygiene DONE; próxima sessão **DOC HYGIENE** (`PROMPT_DOC_HYGIENE`); depois OAuth (creds) ou P2 Colab; Speakers/OS/Gmail/Hermes/island-parity sob demanda.*
