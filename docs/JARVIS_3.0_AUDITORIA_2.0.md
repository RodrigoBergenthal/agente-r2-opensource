# Jarvis 3.0 — Auditoria Técnica do Jarvis 2.0 (Fase 1)

**Data:** 2026-11-21  
**Escopo:** Análise exclusiva de `jarvis2.0/Mark-LVI-main/` (com `Jarvis_base/Mark-LVI-main/` apenas como referência de linha de base do Mark LVI original).  
**Decisão arquitetural travada:** **Opção B** — núcleo 3.0 novo (voz + orquestrador + job runtime + session ledger) + portar e melhorar peças selecionadas do 2.0.  
**Restrição da Fase 1:** Apenas diagnóstico, inventário, matriz de destino, riscos, ordem de ports, avaliação honesta da UI e reserva de desenho da plataforma Google AI Pro / Colab. **Sem roadmap completo e sem código de produto.**

---

## 1. Resumo Executivo — O que é o Jarvis 2.0 de fato

A comparação byte a byte entre `jarvis2.0/Mark-LVI-main/` e `Jarvis_base/Mark-LVI-main/` revela um fato estrutural decisivo para a Opção B:

- **O que o 2.0 construiu de valor real** está concentrado em um núcleo enxuto de evolução:
  - `actions/`: **7 arquivos novos** (`cursor_agent.py`, `project_context.py`, `_project_resolve.py`, `web_research.py`, `agent_desktop.py`, `_progress.py`, `openclaw_ui.py` stub) e **8 modificados** (`browser_control.py`, `computer_control.py`, `file_controller.py`, `proactive.py`, `screen_processor.py`, `video_player.py`, `web_search.py`, `youtube_video.py`).
  - Orquestração e sessão: `main.py` (keep-alive sem ping mid-tool, debounce de `cursor_agent`, stall watchdog de 75 s, nudges de confirmação e fala), `core/prompt.txt`, `core/voice_confirm.py`, `memory/session_memory.py` + `session_state.json`, `planejamento_melhoria.md`.
- **O que permaneceu 100% herdado do Mark LVI original (idêntico byte a byte):**
  - Toda a camada visual e remota: `ui.py` (**7.505 linhas / 324 KB**), `dashboard/` (`server.py`, `app.html`, `login.html`, `crypto-js.min.js`), `core/avatar.py`, `core/avatar_mesh.py`, `core/viseme.py`.
  - **13 das 28 actions** em `actions/`, todo o pacote `providers/`, e **4 módulos mortos do Mark XL** ainda presentes em `core/` (`llm_client.py`, `stt.py`, `tts.py`, `installer.py`).
- **Conclusão técnica:** O 2.0 validou o *comportamento* desejado (Cursor CLI, `web_research`, `agent_desktop` por refs UIA, confirmação por voz, `outcome` estruturado), mas esbarrou no teto estrutural do monólito herdado (`main.py` com 3.376 linhas + `ui.py` com 7.505 linhas + `_receive_audio` bloqueado dentro de `_execute_tool`). Isso confirma plenamente a Opção B: portar a lógica validada e descartar o chassi monolítico.

---

## 2. Inventário Completo do Jarvis 2.0

### 2.1 Entrada e Loop Principal (`main.py` — 3.376 linhas / 170 KB)

Monólito único que acumula:
- Elevação UAC Windows, DPI awareness, extração de visemes via espectro PCM, renderização de `core/prompt.txt`.
- Classe `JarvisLive`: conexão Gemini Live (`google-genai`), fallback opcional para `providers/engine_pipeline.py`, reconexão com `session_resumption_update`, stall watchdog (`_STALL_LIMIT = 75s`), wake word (`openwakeword`), push-to-talk, `EchoGuard` (só no tail), loops de `system_monitor`, `background_monitor`, `proactive_mode`, relay de áudio do `dashboard/`, briefing matinal e encerramento abrupto (`os._exit(0)`).
- **8 tools inline** (não estão em `actions/`): `save_memory`, `recall_memory`, `undo`, `screen_process`, `close_camera`, `system_status`, `manage_monitor`, `shutdown_jarvis`.

### 2.2 `actions/` (28 arquivos — 21 com `TOOL` ativo, 7 auxiliares/serviços)

| Grupo | Arquivos | Status vs Base | Papel real e sobreposições |
| --- | --- | --- | --- |
| **Código / Projeto** | `cursor_agent.py`, `project_context.py`, `_project_resolve.py` | **NEW** | Especialista principal de código via Cursor CLI (`agent -p`, modos `ask`/`plan`/`edit`, `composer-2.5-fast` no ask, recuperação de plano via `docs/PLANO-LAST-AGENT.md` e `~/.cursor/projects/**/agent-transcripts/*.jsonl`). `project_context` gerencia `memory/projects.json`. |
| **Código legado** | `dev_agent.py` (68 KB), `code_helper.py` (21 KB) | **INTACT** | Sobrepõem diretamente `cursor_agent`. `dev_agent` roda em thread background com `core.code_checks` e pasta de upload (ignora `projects.json`); `code_helper` é síncrono para snippets + `screen_debug`. |
| **Pesquisa Web** | `web_research.py` | **NEW** | Busca textual sem browser (`search`, `research`, `fetch_page`, `news`, `price`) com cache em disco (TTL 8 min), exaustão de fontes e `outcome.ask` para desambiguar termo ouvido. Importa helpers de `web_search.py`. |
| **Web legado** | `web_search.py`, `weather_report.py` | **MOD / INTACT** | `web_search` mantida só pelo modo `compare` e helpers compartilhados (circuit breaker 429 de 15 min). `weather_report` só abre Google em inglês no browser sem devolver texto. |
| **Browser** | `browser_control.py` (54 KB) | **MOD (só `TOOL`)** | Híbrido: abre nativo em `go_to`/`search` sem sessão e sobe Playwright em thread dedicada (`BrowserThread`) para `click`, `type`, `smart_click`, `smart_type`, `fill_form`, `get_text`. Evita lock de perfil aberto caindo para `~/.jarvis_profiles/`. |
| **Desktop / UIA** | `agent_desktop.py` (20 KB) | **NEW** | Mãos nativas Windows via binário CLI `agent-desktop` (refs `@...:eN`, `list_windows` → `snapshot` → ação → re-snapshot). Bloqueia `JARVIS` e `Cursor.exe`. |
| **Desktop legado / OS** | `computer_control.py`, `computer_settings.py`, `desktop.py`, `openclaw_ui.py` | **MOD / INTACT / NEW(stub)** | Sobreposição tripla em clique/teclado/scroll/screenshot. `computer_control` desativou `screen_find`/`screen_click` mas manteve `pyautogui` ASCII; `computer_settings` tem ~55 ações úteis de OS (volume/brilho/dark mode/confirm gate) misturadas com atalhos cegos; `desktop.py` ficou só com wallpaper e arrumação do Desktop; `openclaw_ui.py` é stub vazio sem `TOOL`. |
| **Arquivos** | `file_controller.py`, `file_processor.py` | **MOD / INTACT** | `file_controller` (CRUD confinado a `Path.home()`, `send2trash`, `undo`, `voice_confirm.gate`); `file_processor` analisa PDF/DOCX/XLSX/imagem/áudio/vídeo/ZIP/PPTX com Gemini. `organize_desktop`/`list` duplicam `desktop.py`. |
| **Apps & Mensagens** | `open_app.py`, `send_message.py`, `reminder.py` | **INTACT** | `open_app` abre EXEs/URIs sem `shell=True` e verifica processo via `appidentity`. `send_message` tem bom contrato (`started`/`unverified`) e usa clipboard pt-BR, mas tenta importar `plugins/_whatsapp_core.py` (inexistente) e cai em automação cega com `sleep`. `reminder` agenda via `schtasks`/cron. |
| **Mídia & Visão** | `screen_processor.py`, `video_player.py`, `youtube_video.py` | **MOD** | `screen_processor` (sem `TOOL`) faz captura multi-monitor DPI-aware + webcam. `video_player` toca YouTube/vídeo no HUD via `yt-dlp`. `youtube_video` abre no browser, faz `trending` com `region="TR"` por padrão e `summarize` abrindo `tkinter.simpledialog` (bug grave em thread). |
| **Nicho / Serviços** | `flight_finder.py`, `game_updater.py`, `system_monitor.py`, `background_monitor.py`, `proactive.py`, `_progress.py` | **INTACT / MOD / NEW** | `flight_finder` quebra fluxo abrindo nativo e depois Playwright + `USD` fixo. `game_updater` gerencia Steam/Epic. `system_monitor`, `background_monitor` e `proactive` são serviços sem `TOOL` chamados por `main.py`. `_progress.py` envia status ao HUD. |

### 2.3 `core/` (23 arquivos)

- **Ativos de alto valor (lições do 2.0 / Mark LVI):**
  - `outcome.py` — contrato padronizado (`done`, `unverified`, `failed`, `started`, `ask`) + isolamento `<<<UNTRUSTED>>>` contra prompt injection.
  - `voice_confirm.py` — gate de confirmação por voz (`sim`/`pode`/`autorizo`) antes de ações mutantes.
  - `confirm.py` — gate humano fora do alcance do modelo (botão no HUD) para ações destrutivas (`shutdown`/`restart`/`toggle_wifi`).
  - `echo.py` — `EchoGuard` espectral por bandas de energia (usado hoje só no echo tail; base aproveitável para barge-in).
  - `audio_devices.py` — descoberta e sondagem real de dispositivos de áudio/Host API no Windows.
  - `gemini.py` — ladder de modelos Live + chamadas one-shot com timeout, cooldown de quota e fallback.
  - `action_loader.py` & `plugin_loader.py` — descoberta dinâmica e validação de schemas `TOOL`/`PLUGIN`.
  - `appidentity.py`, `lazyimport.py`, `undo.py`, `hotkey.py`, `wake_word.py`, `platform_support.py`, `prompt.txt`.
  - `code_checks.py` & `_smoke_harness.py` — usados exclusivamente por `dev_agent.py`.
  - `avatar.py`, `avatar_mesh.py`, `face_model.obj`, `viseme.py` — pipeline de avatar 3D em software (ver §6).
- **Código morto / legado do Mark XL (zero imports no projeto):**
  - `core/llm_client.py`
  - `core/stt.py`
  - `core/tts.py`
  - `core/installer.py`

### 2.4 `memory/` (6 arquivos)

- `session_memory.py` (866 linhas) + `session_state.json`: estado curto em JSON sobrescrito (16 turnos, 6 `decisions` truncadas a 200 chars, **1 único slot `last_job`**, `by_project`, `pending_voice_confirm`). Contém remendos específicos do 2.0 via regex (`_shaped_plan_facts`, `_FALSE_EDIT_CLAIM`, `_STATUS_HINT`).
- `memory_manager.py` + `long_term.json`: memória persistente em 6 categorias (`identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes`) + até 3 resumos de sessão, com orçamento de prompt (`900` chars core + `420` chars índice `[ALSO REMEMBERED]` consultável via `recall_memory`).
- `config_manager.py`: leitura/escrita de `config/api_keys.json` (mistura segredos com preferências de UI, áudio, plugins e providers).
- `projects.json`: registro de projeto ativo + aliases falados, gerido por `actions/_project_resolve.py`.

### 2.5 `providers/` (12 arquivos)

- **Status:** Arquitetura opcional ativa (inerte quando `mode == "gemini"`, caso atual em `config/api_keys.json` onde `providers` não está definido).
- Permite trocar o motor de voz por pipeline local/customizado (`engine_pipeline.py` = `stt_whisper` → `llm_openai` → `tts_piper`/`tts_system`/`tts_elevenlabs`) emulando a interface do Gemini Live, além de atuar como sidecar/fallback em `core/gemini.py`. Inclui `schema.py` (conversão de schemas e budget de tools), `registry.py`, `audio.py` e `_tests.py` (45 KB).

### 2.6 `plugins/` (2 arquivos)

- **Status:** Vazio na prática — contém apenas `__init__.py` e `_template.py`. Não há nenhum plugin instalado. (`actions/send_message.py:203` tenta importar `plugins._whatsapp_core`, que não existe nesta base.)

### 2.7 `openclaw/` (4 arquivos)

- `agent.py`, `hands.py`, `server.py`, `__init__.py`.
- **Status:** **Código morto / experimento abandonado** (`pywinauto`/`cua_driver` + servidor HTTP em `127.0.0.1:8765`), sem nenhum import em `main.py`, `ui.py` ou `dashboard/`. Confirmado pela docstring de `actions/openclaw_ui.py`.

### 2.8 UI e Dashboard (`ui.py`, `dashboard/`)

- `ui.py` (**7.505 linhas / 324 KB**, PyQt6): janela monolítica idêntica ao Mark LVI original, com `HudCanvas` (avatar 3D software ou reator 2D), painel de telemetria `SYS MONITOR`, `LogWidget` com efeito typewriter, `FileDropZone`, 2 drawers (`Setup` e `Controls`) e 11 overlays manuais (incluindo `ProvidersOverlay` de 1.100 linhas).
- `dashboard/` (`server.py` 60 KB, `app.html`, `login.html`, `crypto-js.min.js` órfão): servidor FastAPI/Uvicorn embutido no loop de `main.py` para controle remoto pelo celular (chat, microfone remoto por WebSocket, upload de até 500 MB, QR code `/auto-login`). Ativo no runtime, mas com bugs de manutenção (ver §4 e §6).

---

## 3. Matriz de Auditoria (Destino para o Jarvis 3.0 — Opção B)

Legenda de destino: **X** indica a decisão principal. (`container` pode ser combinado com `portar+melhorar` quando o worker deve rodar isolado.)

| nome | uso real | portar+melhorar | fundir | matar | núcleo novo | container | notas |
| --- | --- | :---: | :---: | :---: | :---: | :---: | --- |
| `main.py` (voice loop / tool loop) | Alto (coração 2.0) | | | X (monólito) | **X** | | Quebrar 3.376 linhas em `voice/`, `orchestrator/`, `jobs/`, `ledger/`. Live nunca preso em tool longa. |
| `core/prompt.txt` | Alto | **X** | | | **X** | | Enxugar regras redundantes; separar modos **Companion** vs **Foreman**; manter `[UNTRUSTED CONTENT]` e `[VOICE]`. |
| `memory/session_memory.py` | Alto (frágil) | | | X (substituir) | **X** | | Substituir por **Session Ledger** append-only com múltiplos jobs, `awaiting_speak`/`awaiting_user`, sem regex hardcoded (`_shaped_plan_facts`). |
| `memory/memory_manager.py` | Alto | **X** | | | **X** | | Manter memória quente local + orçamento de prompt; adicionar sync de memória fria no Google Drive. |
| `memory/config_manager.py` | Alto | | | X (refazer) | **X** | | Separar segredos (`.env`/keyring) de config versionável (YAML/JSON de equipas, áudio, perfis de barge-in). |
| `actions/cursor_agent.py` | **Muito alto** | **X** | | | | | Top port. Rodar no **Job Runtime** (background + cancelamento real + status parcial + lock por workspace). |
| `actions/project_context.py` + `_project_resolve.py` | **Muito alto** | **X** | | | | | Adicionar `threading.Lock` no store e eliminar `active_fallback` silencioso quando nome não bate. |
| `actions/web_research.py` | **Alto** | **X** | **X** (`web_search`) | | | | Absorver modo `compare` e helpers (`_ddg_*`, `_gemini_search`, circuit breaker) de `web_search.py`. Proteger `_cache_get` com lock e bloquear SSRF em `fetch_page`. |
| `actions/web_search.py` | Legado / helpers | | **X** (→ `web_research`) | X (tool) | | | Matar a tool duplicada após mover `compare` e backends para `web_research`. |
| `actions/agent_desktop.py` | **Alto** | **X** | | | | | Adicionar **pipeline pt-BR (normalizar → clipboard/Unicode)**; exigir confirmação só em ações destrutivas; adicionar lock em `_LAST`. |
| `actions/browser_control.py` | **Alto** | **X** | | | | **X** | Isolar Playwright em **worker/container** para não travar/vazar no host da voz; trocar `el.type(delay=50)` por `fill`/Unicode rápido; padronizar `outcome.*`. |
| `actions/file_controller.py` | Médio-alto | **X** | **X** (`desktop.py` list/org) | | | | Manter confinamento em `home`, `send2trash`, `undo`, `voice_confirm`. Tornar `find`/`disk_usage` assíncronos/canceláveis. |
| `actions/file_processor.py` | Médio | **X** | | | | **X** (opcional) | Bom para PDF/DOCX/XLSX/áudio; no 3.0 avaliar Google File API / Context Cache + worker container para `ffmpeg`/OCR pesado. |
| `actions/open_app.py` | Médio-alto | **X** | | | | | Corrigir `_desktop_search` (trocar `pyautogui.write` ASCII por clipboard/Unicode pt-BR). |
| `actions/computer_settings.py` | Médio | **X** (só OS) | | X (atalhos cegos) | | | Manter volume, brilho, dark mode, `restart`/`shutdown`/`wifi` com `confirm.py`. Matar `new_tab`/`refresh_page`/`close_window` cegos (cobertos por `browser_control`/`agent_desktop`). |
| `actions/screen_processor.py` | Médio | **X** | | | | | Multi-monitor DPI-aware já bem resolvido no 2.0; tornar `mss`/`PIL`/`numpy` lazy. |
| `actions/send_message.py` | Baixo-médio | **X** (se usado) | | | | | Portar apenas se WhatsApp/Telegram entrar no P1/P2; remover referência quebrada a `plugins._whatsapp_core`. |
| `actions/reminder.py` | Baixo-médio | **X** (ou fundir) | **X** (Google Calendar/Tasks) | | | | Avaliar se `schtasks` local ainda faz sentido se Google Calendar/Tasks entrar como conector oficial. |
| `actions/system_monitor.py` | Baixo | **X** (sob demanda) | | | | | Manter apenas consulta sob demanda (`system_status`); remover polling contínuo do painel lateral da UI. |
| `actions/proactive.py` | Baixo | | | | **X** (opcional) | | Se mantido, nasce limpo no orquestrador (Companion) com data em pt-BR e sem interromper jobs. |
| `actions/background_monitor.py` | Baixo | | | | **X** (job agendado) | | Substituir por job recorrente no Job Runtime quando houver demanda real. |
| `actions/computer_control.py` | Redundante | | **X** (só `hotkey`/`clipboard` se faltar) | **X** | | | Redundante com `agent_desktop` + `computer_settings`; `pyautogui.typewrite` quebra pt-BR e `focus_window` tem injeção PowerShell. |
| `actions/dev_agent.py` | Substituído | | | **X** | | | Substituído por `cursor_agent` (e futuras equipas Hermes/OpenBot). 68 KB de complexidade redundante. |
| `actions/code_helper.py` | Substituído | | | **X** | | | Substituído por `cursor_agent` + visão do núcleo. |
| `actions/desktop.py` | Redundante | | **X** (`organize` → `file_controller`) | **X** | | | Wallpaper + duplicação de `file_controller` sem `voice_confirm`. |
| `actions/weather_report.py` | Quebrado/fraco | | **X** (→ `web_research`) | **X** | | | Só abre Google em inglês no browser; `web_research` resolve por voz sem abrir janela. |
| `actions/flight_finder.py` | Quebrado | | | **X** | | | Fluxo quebrado (nativo + Playwright), `USD` fixo, `sleep(5)` síncrono. `web_research` + `browser_control` cobrem melhor. |
| `actions/youtube_video.py` | Frágil/bugado | | **X** (transcript → `web_research` se útil) | **X** | | | Abre `tkinter.simpledialog` em worker thread (crash/trava com Qt), `region="TR"` hardcoded, regex HTML frágil. |
| `actions/video_player.py` | Demo HUD | | | **X** (adiar) | | | Player dual `QMediaPlayer` no HUD é acoplamento alto para baixo ganho no fluxo de voz. |
| `actions/game_updater.py` | Nicho | | | **X** (adiar) | | | 43 KB de automação Steam/Epic fora do núcleo P0; pode virar plugin opcional depois se usado. |
| `actions/openclaw_ui.py` | Stub morto | | | **X** | | | Stub de compatibilidade sem `TOOL`. |
| `actions/_progress.py` | Intermediário | | | X (substituir) | **X** | | Substituir por eventos de progresso nativos do Job Runtime → HUD + Narrator. |
| `openclaw/*` (4 arquivos) | **Morto** | | | **X** | | | Experimento descontinuado (`pywinauto`/`cua_driver`). Matar integralmente. |
| `core/outcome.py` | **Muito alto** | **X** | | | | | Contrato `status` + `<<<UNTRUSTED>>>` é excelente e deve ser base de todos os adapters 3.0. |
| `core/voice_confirm.py` + `core/confirm.py` | **Alto** | **X** | **X** (política única) | | **X** | | Unificar política de risco: baixo risco (executa), médio/mutante (voz), destrutivo OS (botão HUD). |
| `core/echo.py` + `core/audio_devices.py` | **Alto** | **X** | | | **X** | | Base técnica sólida para áudio Windows e calibração de barge-in (headset vs speakers). |
| `core/gemini.py` | **Alto** | **X** | | | **X** | | Evoluir para gateway Google AI Pro (Live + grounding + passes rápidos + File API/Context Cache). |
| `core/action_loader.py` + `core/plugin_loader.py` | Médio | | **X** (Registry único) | | **X** | | Substituir por um **Adapter/Team Registry** unificado com lazy load real e contrato `start/status/cancel/result`. |
| `core/appidentity.py`, `core/lazyimport.py`, `core/undo.py`, `core/hotkey.py`, `core/wake_word.py`, `core/platform_support.py` | Médio | **X** (seletivo) | | | | | Portar sob demanda (ex.: `hotkey` para barge-in/PTT, `appidentity` para `open_app`/`browser`, `undo` para `file_controller`). |
| `core/code_checks.py`, `core/_smoke_harness.py` | Só `dev_agent` | | | **X** | | | Sem `dev_agent`, perdem o consumidor. Testes de fumo do 3.0 devem ser `pytest` limpo. |
| `core/llm_client.py`, `core/stt.py`, `core/tts.py`, `core/installer.py` | **Morto** | | | **X** | | | Restos do Mark XL sem nenhum import. |
| `core/avatar.py`, `core/avatar_mesh.py`, `core/viseme.py`, `face_model.obj` | Cosmético | | | **X** (ou opcional P2) | | | Renderização 3D em CPU na thread Qt. Não arrastar para o núcleo P0 (decisão aberta: indicador minimalista vs avatar opcional). |
| `providers/*` (12 arquivos) | Inativo (0 uso atual) | | | **X** (adiar) | | | Bem estruturado, mas inativo no 2.0 (conta Google AI Pro cobre o núcleo). Não carregar 12 arquivos para o P0; manter interface limpa para fallback futuro. |
| `plugins/*` | Vazio | | | X (recriar) | **X** | | Não há plugins reais; recriar contrato limpo de adapters/plugins no 3.0. |
| `ui.py` (7.505 linhas) | Monólito herdado | | | **X** (monólito) | **X** (HUD 3.0) | | Não portar o monólito. Construir HUD 3.0 mínimo: estado voz, projeto ativo, fila de jobs, última falha/reconnect, painel de conteúdo e settings essenciais. |
| `dashboard/*` | Ativo mas com bugs | | | **X** (adiar P0) | | **X** (se voltar) | Adiar no P0 salvo uso diário real pelo celular. Se reativado no P1+, isolar como serviço/container e corrigir `login.html` (`maxlength=6` vs chave 8 chars) e `/api/wake`. |

---

## 4. Riscos Técnicos Críticos (Evidências do 2.0 → Requisitos do Núcleo B)

### 4.1 Silêncio mid-tool e bloqueio do loop Gemini Live
- **Evidência no 2.0:**
  - Em `main.py:2325-2333`, `_receive_audio()` executa `fr = await self._execute_tool(fc)` **dentro do próprio loop `async for response in self.session.receive()`**. Enquanto uma tool longa (`cursor_agent`, `web_research`) roda — até `_LONG_TOOL_CAP = 900s` (15 min) em `main.py:1812-1838` — o cliente **para de ler frames do servidor Live**.
  - Injetar fala via `plugin_say` / `send_client_content` com `tool_call` aberto causava reconnect do Live e perda da resposta falada (`main.py:896, 1020-1025`), forçando o 2.0 a **suprimir toda fala durante `_long_tool_inflight > 0`**.
  - `cursor_agent.py:173` usa `subprocess.run(...)` síncrono: não há streaming de progresso nem cancelamento de processo se o usuário disser "cancela".
- **Implicação no núcleo B:** Tools longas **jamais** podem segurar um `tool_call` aberto. O `tool_call` do Live deve apenas enfileirar o job no **Job Runtime** e retornar em < 200 ms (`status=started, job_id=...`), liberando o Live para continuar conversando, responder "como vai?" a partir do estado real do job e anunciar o resultado **uma única vez** ao terminar.

### 4.2 Reconnect do Live, socket "half-dead" e amnésia de contexto
- **Evidência no 2.0:**
  - O Live pode ficar "half-dead" (socket aberto, `send_client_content` não falha, mas `receive()` trava para sempre), exigindo `_STALL_LIMIT = 75.0s` (`main.py:330-347, 1097-1120`).
  - Quando o servidor rejeita o `session_resumption_update` handle (`main.py:3254-3267`), o 2.0 recorre ao `SessionMemory` (`memory/session_memory.py`), que tem **1 único slot `last_job`**, 6 `decisions` truncadas a 200 chars (poluídas por dumps de `agent_desktop snapshot`, visível em `memory/session_state.json:23-28`), e depende de regexes frágeis hardcoded para casos passados (`_shaped_plan_facts` em `session_memory.py:84-123`).
  - No `finally` de todo reconnect (`main.py:3348-3349`), `asyncio.create_task(self._save_session_summary())` dispara uma chamada extra ao Gemini sem cancelar/limpar adequadamente, e o shutdown usa `os._exit(0)` (`main.py:1728`), podendo truncar escritas em disco.
- **Implicação no núcleo B:** Substituir `SessionMemory` por um **Session Ledger** append-only (`user_said`, `jarvis_spoke`, `job_started`, `job_progress`, `job_done`, `disconnect`, `reconnect`) com flags explícitas `awaiting_speak` e `awaiting_user`, reconstrução determinística de resumo curto pós-reconnect e frase falada consciente ("Reconectei — o job X ainda está rodando / terminou").

### 4.3 Barge-in desligado e ruído ambiente virando turno falso
- **Evidência no 2.0:**
  - Em `main.py:1956-1965`, durante `jarvis_speaking == True`, `_listen_audio()` executa `return` imediato: **barge-in por voz está completamente desligado**. O usuário só consegue cortar falando via botão `ESC` na UI.
  - `EchoGuard` (`core/echo.py`) roda apenas durante o `_tail_active()` após a fala terminar (`main.py:1973-1982`).
  - Sem gate calibrado/filtro de ruído, som ambiente vira transcrição fantasma no Live — evidência direta em `memory/session_state.json:43`: `"User: 나를 소원해졌대, 딱히"` (ruído transcrito em coreano, fazendo o Jarvis responder à toa).
- **Implicação no núcleo B:** Barge-in de primeira classe com 3 camadas: (1) perfis explícitos **Headset** (agressivo, latência alvo < 200 ms) vs **Speakers** (conservador com `EchoGuard` calibrado + hotkey); (2) corte imediato local por comando curto ("para", "chega") drenando playback em fatias ≤ 50 ms e cancelando turno; (3) filtro mínimo de idioma/ruído antes de poluir o ledger.

### 4.4 Qt threads, concorrência e crashes silenciosos
- **Evidência no 2.0:**
  - `ui.py:2992-2994, 3737-3740` (`ProvidersOverlay._prepare` e `_install`): chamam `QTimer.singleShot(0, ...)` **dentro de `threading.Thread` Python** (sem event loop Qt) — falha silenciosamente e nunca atualiza a UI.
  - `ui.py:3654, 3680`: `QApplication.processEvents()` dentro de slots cria risco clássico de reentrância/use-after-free de widgets.
  - `main.py:3325`: a thread `asyncio` lê diretamente `self.ui._win._ready` (atributo interno de `QMainWindow` na thread Qt).
  - `actions/youtube_video.py:315`: `_handle_summarize()` abre `tkinter.simpledialog` a partir de uma worker thread com `QApplication` ativo — risco direto de freeze/crash.
  - `ui.py:7370-7376`: `JarvisUI.glance` acessa `self._avatar` (inexistente) e engole `AttributeError`.
  - Estado compartilhado sem lock: `HudCanvas._live_amp`/`_visemes` (`ui.py:479-598`), `web_research._cache_get` (`web_research.py:48-59`), `_project_resolve.load_store/save_store`, `agent_desktop._LAST`, `_progress._last_speak_at`.
  - `HudCanvas` roda `_step` a 60 Hz e rasterização 3D em CPU (`QPainter` + NumPy) na thread principal da GUI.
- **Implicação no núcleo B:** Isolamento estrito UI ↔ Runtime via barramento de eventos tipados (fila thread-safe / `pyqtSignal` puro, zero leitura direta de widgets fora da main thread, zero `processEvents`, zero `tkinter` em tools, zero `QTimer.singleShot` em worker threads).

### 4.5 Escrita em pt-BR quebrada (acentos, cedilha e velocidade)
- **Evidência no 2.0:**
  - `computer_control.py:176-197`: `_type()` usa `pyautogui.typewrite()` (ASCII US apenas — derruba `á, é, ã, ç`) e `_smart_type()` só usa clipboard para `len(text) > 20` (strings curtas perdem acentos).
  - `open_app.py:83`: fallback `_desktop_search()` usa `pyautogui.write()` (ASCII-only).
  - `agent_desktop.py:378-385`: quando `set-value` falha em campos rich do Windows (Notepad moderno, Electron), cai para `agent-desktop --headed type <ref> -- <text>` sem normalização pt-BR nem via clipboard/Unicode garantida.
  - `browser_control.py:835, 878, 924`: usa `el.type(text, delay=50)` (50 ms/caractere = 5 s para 100 chars; lento e propenso a timeout em textos maiores).
- **Implicação no núcleo B:** Criar um **pipeline único de escrita pt-BR** (`gerar → normalizar NFC/acentos → entrega Unicode/clipboard com preservação do clipboard anterior → verificação`) compartilhado por `agent_desktop`, `browser_control` (`fill` com fallback Unicode) e `open_app`.

### 4.6 Segurança e dívidas de higiene detectadas no código
- **Command injection em PowerShell:** `actions/computer_control.py:292` interpola `title` direto em `AppActivate("{title}")` sem escape (mitigado ao matar `computer_control`).
- **SSRF em `fetch_page`:** `actions/web_research.py:252-275` aceita qualquer `http(s)://`, incluindo `127.0.0.1` / IPs privados da LAN.
- **Login manual quebrado no dashboard:** `dashboard/server.py:750` gera chave de **8 caracteres**, mas `dashboard/static/login.html:142,185` limita o input a `maxlength="6"` e faz auto-submit no 6º caractere.
- **Endpoint órfão:** `POST /api/wake` em `dashboard/server.py:825` nunca é conectado por `main.py` (`set_wake_callback` nunca é chamado).

---

## 5. Top 10 Ports na Ordem Certa para o Núcleo B

A ordem abaixo respeita dependências técnicas de baixo para cima: primeiro a fundação sem a qual nenhum port fica estável, depois os 4 pilares de produtividade do Rodrigo já validados no 2.0, e por fim memória, equipas e conectores.

| Ordem | Peça (origem 2.0 → destino 3.0) | Por que nesta posição | Melhoria obrigatória no port (portar ≠ copiar) |
| :---: | --- | --- | --- |
| **1** | **Núcleo B: Voice Host + Job Runtime + Session Ledger** *(novo, usando lições de `main.py`, `core/echo.py`, `core/audio_devices.py`, `core/outcome.py`, `core/confirm.py`, `core/voice_confirm.py`)* | Sem Job Runtime desacoplado do Live, Ledger durável e barge-in calibrado, qualquer tool portada herda silêncio mid-tool e amnésia. | Contrato único `start/status/cancel/result`; Live nunca bloqueado; barge-in headset/speakers; `outcome` + `<<<UNTRUSTED>>>` nativos; política unificada de confirmação. |
| **2** | **`project_context` + `_project_resolve`** *(de `actions/project_context.py`, `_project_resolve.py`)* | Dependência direta do `cursor_agent` e do indicador de projeto ativo no HUD 3.0. | Lock no `projects.json`; remover `active_fallback` silencioso em nome inexistente; integrar ao Session Ledger. |
| **3** | **`cursor_agent`** *(de `actions/cursor_agent.py`)* | Maior entrega de valor do 2.0; valida o Job Runtime com job longo real (`ask`/`plan`/`edit`). | Execução assíncrona (`Popen` cancelável, não `subprocess.run`), lock por workspace (evita 2 edits simultâneos no mesmo repo), status no HUD, aviso único ao concluir, sem `\n\n` quebrando `agent.cmd`. |
| **4** | **`web_research` (fundido com `web_search`)** *(de `actions/web_research.py` + `web_search.py`)* | Segunda tool mais usada; elimina duplicação `web_search` vs `web_research` e `weather_report`. | Absorver modo `compare` e circuit breaker; integrar grounding Gemini da conta Pro; lock em `_cache_get`; bloqueio SSRF em `fetch_page`; rodar como job não-bloqueante quando aprofundar. |
| **5** | **Pipeline pt-BR + `agent_desktop`** *(de `actions/agent_desktop.py` + novo normalizador pt-BR)* | Resolve uma das dores P0 (escrita pt-BR com acentos) e entrega controle nativo confiável. | Normalização pt-BR + entrega Unicode/clipboard; confirmação por voz só em ações destrutivas (não em todo clique/Enter); lock em `_LAST`; corrigir regex `_COMBO`. |
| **6** | **`browser_control` em worker/container** *(de `actions/browser_control.py`)* | Terceiro pilar validado, mas Playwright no processo da voz consome RAM/CPU e dá flake. | Isolar Playwright em **container/worker local** com o mesmo contrato de job; `fill()`/Unicode rápido em pt-BR; padronizar 100% em `outcome.*`; sessão persistente limpa. |
| **7** | **Memória longa + Google Drive Sync** *(de `memory/memory_manager.py` + novo conector Google OAuth)* | Fecha continuidade de longo prazo e inaugura o conector Google único da plataforma AI Pro. | Memória quente local + artefatos/memória fria no Drive (sem segredos); OAuth único com scopes mínimos opt-in. |
| **8** | **Adapters de Equipas (Hermes / OpenBot / Docs)** *(novo no Registry do núcleo B)* | Habilita o salto de produto do 3.0: orquestrar especialistas configuráveis por YAML. | Mesmo contrato `start/status/cancel/result` + notificação `voice+hud` + roteamento por intent (Companion vs Foreman). |
| **9** | **Utilitários locais enxutos (`file_controller`, `open_app`, `computer_settings` OS, `screen_processor`)** *(de `actions/`)* | Complementam o dia a dia no Windows sem trazer peso morto. | `file_controller` absorve `desktop.organize`; `open_app` ganha escrita pt-BR; `computer_settings` perde atalhos cegos; `screen_processor` 100% lazy. |
| **10** | **Conectores Google Workspace / Home / Slot Colab** *(novo — `file_processor` via File API, Calendar/Gmail/Docs, Home, Colab)* | Expande a plataforma depois que o núcleo e os 4 pilares locais estão sólidos. | Opt-in por domínio; **slot `colab` já reservado no contrato de jobs desde o desenho do passo 1**, implementação apenas com caso de uso concreto. |

---

## 6. Achados Honestos sobre a UI (Demo Mark LVI vs Útil no Dia a Dia)

A auditoria de `ui.py` (7.505 linhas / 324 KB) deixa claro que **a interface atual é 100% a vitrine original do Mark LVI** — nada nela foi pensado para o fluxo real de voz + orquestração de jobs do Rodrigo.

### 6.1 O que é claramente "efeito demo Mark LVI" (descartar no núcleo P0)
- **Avatar 3D em software (`core/avatar.py`, `avatar_mesh.py`, `viseme.py`):** 468 vértices / ~1.000 triângulos rasterizados em **100% CPU via `QPainter` + NumPy** na thread principal da GUI (timer a 60 Hz `_step`, repaint a 30 Hz ativo / 20 Hz ocioso). Visualmente impressiona em vídeo de demo, mas compete por CPU/GIL na máquina de voz e não informa nada sobre jobs ou projeto ativo. *(Decisão aberta para Fase 2: substituir por indicador vetorial minimalista de estado/nível de áudio e deixar avatar fora do P0 ou estritamente opcional.)*
- **Painel `SYS MONITOR` + selos falsos (`ui.py:5477-5547`):** 5 barras de CPU/RAM/Rede/GPU/Temp com polling constante (`psutil`/NVML/WMI) e badges estáticos decorativos (`AI CORE ACTIVE`, `SEC CLEARED`, `PROTOCOL LVI`) que ocupam 1/4 da tela sem relação com o assistente.
- **Typewriter de 6 ms/caractere no `LogWidget` (`ui.py:1041-1099`):** atrasa artificialmente a leitura de logs e respostas longas apenas por estética retrô.
- **Roda cromática `HueWheel` + `retheme_all_widgets` (`ui.py:174-200, 1573-1665`):** reescreve CSS de todos os widgets via `.replace()` de strings hex — cosmético e frágil.
- **`ClipboardPanel` automático (`ui.py:3792-3876`):** abre popup toda vez que o usuário copia qualquer texto ≥ 10 caracteres no Windows — intrusivo no trabalho real de código/estudo.
- **Animação "marching ants" a 25 FPS no `FileDropZone`** e **player dual `QMediaPlayer` de YouTube embutido no HUD (`ui.py:4516-4631`)**.
- **Overhead de menus:** `ProvidersOverlay` sozinho tem ~1.100 linhas para configurar pipelines que nem estão em uso.

### 6.2 O que é genuinamente útil (manter/redesenhar no HUD 3.0)
- **Controles de voz de acesso imediato:** estado claro (`LISTENING` / `SPEAKING` / `THINKING` / `SLEEPING` / `MUTED`), botão/atalho Mute (`F4`), Interrupt (`ESC`), Push-to-Talk e perfil Headset/Speakers.
- **`AudioDeviceOverlay` (simplificado):** seleção de microfone/saída + teste real de áudio + volume.
- **`ConfirmBanner`:** barreira humana fora do controle do LLM para ações destrutivas.
- **Painel de conteúdo (`_content_panel`):** exibir resultados de `web_research`, diffs/planos do `cursor_agent` e revisões estruturadas (o que não cabe só em áudio).
- **`MemoryOverlay` (simplificado):** ver e esquecer fatos da memória longa.
- **Input de texto + drop de arquivo/pasta** (sem animação 25 FPS) como fallback silencioso para a voz.

### 6.3 O que o 2.0 **não tem** na UI e o 3.0 precisa desde o início
- **Painel de Jobs ativos:** lista viva (`job_id`, adapter/equipa, status `running`/`done`/`failed`, tempo decorrido, botão `Cancelar`).
- **Badge de Projeto Ativo:** mostra sempre qual repositório está selecionado no `project_context` (evita editar o projeto errado).
- **Indicador de Saúde da Sessão Live:** último reconnect, estado de restauração do ledger e última falha visível sem precisar caçar terminal.

### 6.4 Veredito honesto sobre `dashboard/` (controle remoto web/celular)
- Embora esteja ativo no runtime do 2.0 (FastAPI/Uvicorn embutido no `main.py`, microfone remoto por WebSocket, upload de 500 MB), apresenta sinais claros de abandono parcial: login manual quebrado (`maxlength="6"` para chave de 8 chars), `POST /api/wake` desconectado e `crypto-js.min.js` (60 KB) órfão.
- **Recomendação:** **não portar no P0**. Só ressuscitar em P1/P2 (e isolado como serviço/container separado do processo de voz) se o Rodrigo confirmar uso frequente pelo celular.

---

## 7. Google AI Pro como Plataforma + Slot Colab (Apenas no Desenho)

A conta **Google AI Pro** do Rodrigo deve ser tratada na arquitetura do núcleo B como um **ecossistema de capacidades plugáveis**, não apenas uma `GEMINI_API_KEY` para o canal Live. **Princípio: abrir a porta no desenho (contratos e slots), sem forçar implementação de tudo no P0.**

### 7.1 Mapa conceitual de camadas da plataforma

| Camada | Recursos Google | Papel no desenho do Jarvis 3.0 | Status de validação (para Fase 2) |
| --- | --- | --- | --- |
| **Voz & Raciocínio** | Gemini Live + modelos Gemini Pro/Flash | Canal de voz principal + passes rápidos de orquestração/normalização pt-BR/resumo. | Confirmado (já usado via API key no 2.0; validar limites/quotas da conta Pro vs AI Studio). |
| **Grounding & Contexto** | Google Search Grounding, File API, Context Cache | Factos/preços sem abrir browser; leitura de PDFs/repos longos sem estourar janela local. | Grounding já usado em `web_search.py`; File API/Context Cache a validar no P1. |
| **Engenharia de Prompts** | Google AI Studio | Laboratório versionado para prototipar prompts (Companion/Foreman) e schemas de tools, exportando artefatos para o repo. | Fluxo de trabalho confirmado; sem acoplamento de runtime. |
| **Memória Fria & Artefatos** | Google Drive | Sincronização de memória longa, research packs, planos e troca de inputs/outputs com workers remotos. **Segredos nunca vão para Drive aberto.** | Requer OAuth Google único com scopes mínimos (opt-in). |
| **Compute Elástico Remoto** | **Google Colab** | Worker remoto opcional (`adapter: colab` / `job_type: remote_notebook`) para cargas que não devem rodar no PC da voz. | **Slot reservado no desenho P0**; implementação P1/P2 quando houver 1–2 casos reais. |
| **Produtividade & Casa** | Calendar, Gmail, Docs/Sheets, Tasks/Keep, NotebookLM, Home/Nest | Conectores opt-in sob o mesmo OAuth Google (ou Home Assistant se for o stack da casa). | A validar na Fase 2 (`DECISOES_ABERTAS.md`) o que a conta Pro inclui de fato vs Workspace/Cloud pago à parte. |

### 7.2 Desenho do Slot Colab (Worker Remoto Opcional)

No núcleo B, **tools locais, workers em containers locais e notebooks remotos no Colab compartilham exatamente o mesmo contrato de job**:

```text
Orchestrator (Live)
   └─ Job Runtime (contrato único: start / status / cancel / result)
         ├─ Local Host Adapters    → cursor_agent, agent_desktop, file_controller
         ├─ Local Container Workers → browser_control (Playwright), file_processor pesado, adapters isolados
         └─ Remote Compute Slot    → colab (job_type: remote_notebook)  [SLOT RESERVADO — build P1/P2]
               └─ Ponte de artefatos: Google Drive (input notebook/dados → output resumo/arquivo/URL)
```

- **Quando acionar o slot Colab:** apenas sob pedido explícito ("roda isso no Colab") ou para jobs pesados/GPU/experimentais (treino leve, análise pesada de dados, protótipo isolado) — **nunca** como caminho padrão de tarefas locais rápidas.
- **Fluxo conceitual:** template/notebook preparado no Drive → despacho via adapter `colab` → acompanhamento assíncrono no Job Runtime (sem travar a voz) → resultado devolvido via arquivo/URL no Drive e narrado em 1–2 frases pelo Jarvis.
- **Trade-offs e riscos honestos (sem "magia"):**
  - Colab tradicional é orientado a sessão interativa no browser; execução headless automatizada exige definir mecanismo realista na Fase 2 (ex.: runtime Colab / notebook via Drive + webhook/polling, ou avaliar se Vertex/Cloud Run paga menos atrito que automação de sessão Colab).
  - Sujeito a timeouts de ociosidade, limites de GPU da conta Pro e expiração de sessão/auth Google.
  - Por isso, **no P0 existe apenas o slot no contrato de jobs e no registry** — evita redesenhar a arquitetura depois, sem desperdiçar esforço antes de haver 1–2 casos de uso concretos.
