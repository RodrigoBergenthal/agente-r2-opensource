# Jarvis 3.0 — Revisão Técnica do P0 (Fatia P0.1–P0.4, Pré-P0.5)

**Data:** 2026-11-21  
**Escopo:** Revisão só leitura de `jarvis3/` (P0.1–P0.4, 137 testes `pytest` passando) confrontada com `docs/JARVIS_3.0_ARQUITETURA.md`, `docs/JARVIS_3.0_CONTRATO_EQUIPES.md`, `docs/JARVIS_3.0_UI_E_UX.md`, `docs/JARVIS_3.0_ROADMAP.md` e `docs/JARVIS_3.0_DECISOES_ABERTAS.md`.  
**Restrições respeitadas:** zero código de produto alterado, zero adapters reais implementados, `jarvis2.0/` congelado, zero secrets, sem Docker/OAuth.

---

## 1. O que já está Sólido vs Stub / Incompleto

### 1.1 Sólido (pronto como base do Núcleo B)

| Módulo | Arquivos | Por que está sólido |
| --- | --- | --- |
| **Session Ledger** | `jarvis3/ledger/{models,store,recovery}.py` | JSONL append-only thread-safe, `os.fsync` automático em eventos críticos, tolerância a linha truncada pós-crash, projeção determinística (`awaiting_speak`/`awaiting_user`, múltiplos jobs) e `build_recovery_block`/`build_resume_phrase` sem regex ad-hoc. |
| **Job Runtime & Locks** | `jarvis3/jobs/{contracts,locks,runtime}.py` | `start()` assíncrono `< 200 ms`, `LockManager` serializando escrita no mesmo `workspace_id` enquanto libera leituras/outros workspaces em paralelo, timeout e cancelamento cooperativo→forçado, encapsulamento automático `<<<UNTRUSTED>>>`. |
| **Outcome** | `jarvis3/orchestrator/outcome.py` | Contratos `started`/`done`/`unverified`/`failed`/`ask` e `wrap_untrusted` neutralizando breakout de `<<<END_UNTRUSTED>>>`. |
| **Project Context** | `jarvis3/memory/projects.py` | `threading.Lock` + escrita atômica (`temp` + `os.replace`), fronteira estrita `allowed_roots`, **zero `active_fallback` silencioso**, desambiguação `Outcome.ask`, emissão limpa no `EventBus` e `SessionLedger`. |
| **Normalizador pt-BR + Win32 Clipboard** | `jarvis3/ptbr/{normalizer,injector}.py` | NFC preservando diacríticos pt-BR, `detect_ascii_loss`, `WindowsClipboard` via `ctypes` (`CF_UNICODETEXT = 13`) sem `tkinter`/`PyQt6`, restauração garantida em `finally`. |
| **HUD 3.0 & Ponte Qt** | `jarvis3/hud/{events,bridge,theme,main_window}.py`, `widgets/*.py` | `events.py` 100% puro Python, `QtUiBridge` via `QueuedConnection`, 6 blocos enxutos sem avatar 3D/typewriter/`dashboard/`/`processEvents`, timer único 1 Hz no `JobsPanel`, atalhos `F4`/`ESC`/`Ctrl+K`. |
| **Barge-in & Watchdog** | `jarvis3/voice/{barge_in,echo_guard,watchdog}.py` | Perfis manuais `notebook_headset` ↔ `speakers` com `auto_switch=False` travado, Goertzel multi-banda em stdlib, filtro de scripts fantasma (`is_valid_transcript`), `StallWatchdog` assíncrono. |
| **Configs & Higiene** | `jarvis3/config/*.yaml`, `loader.py`, `tests/test_hygiene_p01.py` | Zero secrets, guarda estática bloqueando `PyQt6` fora de `jarvis3/hud/`, `tkinter`, `jarvis2`, `openclaw`, `processEvents`, `os._exit` e `HoloAvatar`. |

### 1.2 Stub / Incompleto (exige fechamento antes de rodar o Golden Path real)

| Peça | Local atual | O que falta de fato |
| --- | --- | --- |
| **Transporte Gemini Live real** | `jarvis3/voice/live_client.py:336-352` | `_open_google_genai_session()` levanta `NotImplementedError`. Hoje só `FakeLiveSession` funciona. Também falta ler a ladder de modelos de `settings.yaml` (hoje hardcodado `"gemini-2.5-flash-native-audio-preview"`). |
| **Loop de microfone no `VoiceHost`** | `jarvis3/voice/host.py` | `VoiceHost.start()` sobe apenas `run_receive_loop()`. Não existe task de captura lendo `audio_io.read_chunk()`, chamando `handle_mic_chunk()` e publicando `audio_level` (RMS) para a `VoiceBar`. |
| **Eventos do `VoiceHost` no `EventBus`** | `jarvis3/voice/host.py` | `VoiceHost` muda `self.state` e grava `user_said`/`jarvis_spoke` no `SessionLedger`, mas **não publica** `voice_state_changed`, `user_said` nem `jarvis_spoke` no `EventBus` — portanto o HUD não vê transições `LISTENING ↔ SPEAKING` nem falas vindas da voz. |
| **Driver Windows de Paste (`Ctrl+V`)** | `jarvis3/ptbr/injector.py` | Existe `WindowsClipboard`, mas **não existe `WindowsPasteDriver`** (`SendInput` Win32 `Ctrl+V`). Hoje há apenas `MockPasteDriver`. |
| **Política Unificada de Confirmação** | *(ausente: `jarvis3/orchestrator/confirm_policy.py`)* | `JobState.AWAITING_CONFIRM` e `ConfirmBanner` existem isolados, mas nada no `JobRuntime`/`OrchestratorRouter` intercepta `risk_level >= 1` (`edit` por voz Nível 1; destrutivo no `ConfirmBanner` Nível 2) nem aplica timeout fail-closed. |
| **Backends reais de `code_agent`** | `jarvis3/adapters/code_agent/adapter.py` | Apenas `StubCodeAgentBackend`. Faltam `backend_antigravity.py` (`google-antigravity` SDK) e `backend_cursor.py` (`agent.ps1` via `Popen` cancelável). |
| **Adapters `web_research` e `agent_desktop`** | *(ausentes em `jarvis3/adapters/`)* | Ainda não portados/implementados (previstos para P0.5). |
| **Wiring parcial do HUD** | `jarvis3/hud/bridge.py`, `main_window.py` | `SubmitUserText` não envia texto `companion` ao Live; `SelectProject` não chama `ProjectContextManager`; `JobsPanel.open_artifact_requested` e `VoiceBar.ptt_toggled` não estão conectados no `HudMainWindow`; `SettingsDrawer` ainda não existe. |
| **Bootstrap, Prompts e Telemetria** | `jarvis3/app.py`, `config/prompts/`, `telemetry/` | Todos ainda skeletons vazios (sem `app.py`, sem `system_core.md`/`mode_companion.md`/`mode_foreman.md`, sem `local_metrics.py`). |

---

## 2. Riscos e Bugs Encontrados Antes da P0.5

### 2.1 Threading e Event Loop (Crítico)
1. **`EventBus` descarta handlers `async` quando publicado de worker thread (`jarvis3/events.py:90-100`):** `_dispatch()` chama `asyncio.get_running_loop()` na thread chamadora. Se um evento (ex.: `job_done`, `project_changed`, `hotkey`) for publicado de uma `threading.Thread` ou da thread Qt, handlers `async` como `VoiceHost._on_job_terminal_event` são **silenciosamente ignorados** porque não há loop rodando naquela thread. O `EventBus` precisa aceitar `attach_loop(loop)` e usar `loop.call_soon_threadsafe(...)`.
2. **`HotkeyManager` ignora callbacks `async` no Windows e sequestra `SPACE` (`jarvis3/voice/hotkeys.py:19, 145-159, 181-189`):** `_poll_loop` roda em `threading.Thread` (`jarvis3-hotkey-poll`) e invoca `asyncio.get_running_loop()`, que sempre falha nessa thread — ou seja, `voice_host.handle_hotkey` nunca será executado pelo hook global Windows. Além disso, `"ptt": "SPACE"` usa `GetAsyncKeyState(0x20)` globalmente, disparando PTT toda vez que o usuário aperta espaço em qualquer programa (deveria ser `F8`/`Right Ctrl` conforme `UI_E_UX.md` §2.3).
3. **`HudRuntimeWiring._schedule_coro` pode bloquear a Qt Main Thread (`jarvis3/hud/bridge.py:623-632`):** quando `self._loop` é `None` ou não está rodando, cai em `asyncio.run(coro)` de forma síncrona dentro do slot da thread Qt.
4. **`JobRuntime.status()` lê estruturas sem lock (`jarvis3/jobs/runtime.py:63-65, 392-420`):** `_jobs`, `_order` e `_pending_nudges` são lidos sincronamente por outros componentes sem `threading.Lock`, com risco de `RuntimeError: dictionary changed size during iteration` em acesso cross-thread.

### 2.2 Live Mid-Tool e Narrator (Alto)
5. **Barge-in não descarta áudio em trânsito do turno interrompido (`jarvis3/voice/host.py:160-164, 307-351`):** `interrupt()` drena o playback e muda `state = "LISTENING"`, mas não mantém flag `_interrupted` até o próximo `turn_complete` (nem sinaliza cancelamento ao servidor). O próximo `LiveFrame(audio_pcm=...)` que já estava no socket recoloca `state = "SPEAKING"` e volta a tocar o resto da fala cortada.
6. **Janela de race com múltiplos `tool_calls` no mesmo frame (`jarvis3/voice/host.py:174-176` vs `live_client.py:126-142`):** `process_frame()` chama `tool_call_scope(1)` em loop para cada `tc` em `frame.tool_calls`. Entre o 1º e o 2º `tool_call`, `inflight_tool_calls` cai para `0` enquanto a 2ª chamada ainda está aberta no servidor — se um nudge disparar nesse instante, viola o protocolo Live. Deve envolver o loop todo com `with self.live_client.tool_call_scope(len(frame.tool_calls)):`.
7. **Nudge marcado como anunciado antes da entrega real (`jarvis3/orchestrator/narrator.py:184-228` + `voice/host.py:426-428`):** `flush_if_safe()` consome `consume_pending_nudges()` e grava `job_announced` no `SessionLedger` **antes** de `await send_fn(instruction)`, e `VoiceHost._send_nudge` descarta o `bool` de retorno de `safe_send_client_content()`. Se o envio falhar ou retornar `False`, o aviso único do job é perdido permanentemente.
8. **Falsos positivos no roteamento local + efeito colateral em `classify_utterance` (`jarvis3/orchestrator/router.py:98, 114, 237-250`):** `_matches_phrase` casa `"cancela"` ou `"status"` em qualquer posição da frase (ex.: *"me explica o campo status do ledger"* dispara `status_query`; *"explica o botão cancela"* dispara `cancel_job`), e `classify_utterance()` chama `narrator.format_status_answer()`, mutando `announced=True` apenas ao classificar.
9. **`status_query` injeta resposta como turno de usuário (`jarvis3/voice/host.py:245-251`):** ao classificar `status_query`, envia `action.reply_text` cru em `safe_send_client_content` (como `role="user"`), o que no Live real fará o modelo responder *sobre* o texto ou competir com a resposta do próprio turno de voz que já foi enviado ao Live.

### 2.3 Barge-in e Áudio (Médio-Alto)
10. **Eco enviado ao servidor no perfil `speakers` (`jarvis3/voice/host.py:258-275`):** `handle_mic_chunk()` chama `send_realtime_audio(pcm)` mesmo quando `self.state == "SPEAKING"` e `barge_in` retornou `should_interrupt=False`. No perfil `speakers`, o servidor Live receberá o próprio áudio das caixas e se auto-interromperá. Além disso, `in_tail` (`tail_ms: 250`) nunca é calculado nem passado a `barge_in.evaluate_audio(...)`.

### 2.4 Registry, Job Runtime e Ledger (Médio)
11. **`AdapterRegistry.resolve()` ignora `enabled: false` (`jarvis3/jobs/registry.py:146-186`):** equipes marcadas com `enabled: false` em `teams.yaml` (ex.: `home_automation`, `remote_compute`) não são barradas por `resolve()`.
12. **`CodeAgentAdapter` seta `read_only`/`workspace_lock` depois da aquisição de lock (`jarvis3/adapters/code_agent/adapter.py:228-235`):** `JobRuntime` calcula `lock_keys` em `runtime.py:136` *antes* de chamar `adapter.start()`. Se uma chamada usar `team="code_agent"` em vez de `team="code_repo"`, o lock exclusivo de `edit` não será aplicado.
13. **Metadados ausentes nos eventos de job (`jarvis3/jobs/runtime.py:169-178, 216-220, 310-318`):** `job_started` não leva `backend` resolvido (nem há evento de atualização após `adapter.start()`), e `job_done` não publica `has_artifact`/`artifacts` — logo o botão `"Abrir no Painel"` do `JobsPanel` nunca aparece a partir de eventos do `JobRuntime`.
14. **Cancel reason sobrescrito (`jarvis3/jobs/runtime.py:208, 252`):** `_finalize_cancelled` recebe `reason="user_voice"` hardcoded em vez de `record.cancel_reason` (apagando `"hud_button"` quando cancelado pela UI).

### 2.5 Pipeline pt-BR (Médio)
15. **Race de restauração do clipboard no Windows (`jarvis3/ptbr/injector.py:206, 233-239`):** `restore_delay_s=0.0` funciona com `MockPasteDriver` (síncrono), mas no Windows real `Ctrl+V` é processado assincronamente pela janela alvo — restaurar o clipboard em `0 ms` faz o Bloco de Notas colar o conteúdo anterior (`ORIGINAL_CLIP`) em vez do texto novo. Em Windows real precisa de delay padrão (~`0.08–0.12 s`) antes da restauração.

---

## 3. Gaps de Integração: `app.py` + Dia Golden Path (8 Frases)

Mapeamento objetivo do que falta ligar para sair de "137 testes unitários verdes" para o **Dia Golden Path real no Windows** (`docs/JARVIS_3.0_ROADMAP.md` §4):

| # | Frase Golden Path | O que já existe (P0.1–P0.4) | Gaps concretos a ligar |
| :---: | --- | --- | --- |
| **1** | **Job longo + conversa livre** | `JobRuntime.start < 200ms`, `VoiceHost` não-bloqueante, `JobsPanel` | (a) Transporte `google-genai` real em `live_client.py`; (b) `_mic_loop` em `VoiceHost`; (c) publicar `voice_state_changed`/`user_said`/`jarvis_spoke` no `EventBus`; (d) `code_agent` real (`ask`). |
| **2** | **"Como vai?" / "Terminou?"** | `Narrator.format_status_answer`, nudge único, `JobsPanel` | (a) Corrigir ordem `mark_announced` pós-envio no `Narrator`; (b) publicar `has_artifact` + `ContentReady` ao terminar job para abrir relatório no `ContentPanel`; (c) conectar `JobsPanel.open_artifact_requested` no `HudMainWindow`. |
| **3** | **Cancelamento por voz** | `JobRuntime.cancel`, `OrchestratorRouter` cancel | (a) Cancelamento real de subprocesso/SDK no `code_agent` (matar árvore de processos `agent.ps1` sem processo órfão); (b) restringir matching de `"cancela"` no router para evitar falso positivo em conversa normal. |
| **4** | **Barge-in `"para"`** | `BargeInEngine`, `MockAudioIO`/`SoundDeviceAudioIO`, `ESC` | (a) Flag `_interrupted` até `turn_complete` no `VoiceHost`; (b) `SoundDeviceAudioIO.start()` + `_mic_loop` + `audio_level` no `EventBus`; (c) passar `loop` ao `HotkeyManager` e trocar `ptt` default de `SPACE` para `F8`/`RCTRL`; (d) gravar `barge_in_latency_ms` em `telemetry/local_metrics.py`. |
| **5** | **Escrita pt-BR com acentos** | `normalize_ptbr`, `WindowsClipboard`, `PtBrTextInjector` | (a) `WindowsPasteDriver` (`SendInput` `Ctrl+V`) com `restore_delay_s >= 0.08s`; (b) adapter `agent_desktop` usando `PtBrTextInjector`. |
| **6** | **Reconnect com retomada consciente** | `SessionLedger`, `build_recovery_block`, `build_resume_phrase`, `LiveHealthBadge` | (a) Wire de `session_resumption_update` e tratamento de `ResumptionRejectedError` no cliente `google-genai` real; (b) garantir `VoiceHost.handle_disconnect` funcionando em loop contínuo de reconexão com backoff. |
| **7** | **Troca de projeto + `code_agent` `ask`/`edit` com confirmação** | `ProjectContextManager` + `ProjectChanged` no HUD | (a) Registrar `project_context` como tool inline no `OrchestratorRouter` e ligar `SelectProject` do HUD ao `ProjectContextManager`; (b) implementar `ConfirmPolicy` (`jarvis3/orchestrator/confirm_policy.py`) com gate Nível 1 (voz *"Posso editar…?"* → *"Sim, pode"*) e Nível 2 (`ConfirmBanner` com timeout fail-closed); (c) `code_agent` real (`ask` + `edit` + diff no `ContentPanel`). |
| **8** | **Pesquisa web com desambiguação** | `Outcome.ask`, `SessionLedger.awaiting_user` | (a) Implementar adapter `web_research` fundido (`search`/`research`/`news`/`price`/`compare`/`fetch_page` + grounding + cache com lock + anti-SSRF); (b) emitir `ContentReady` sanitizado com `unwrap_untrusted` ao concluir. |

### Peças transversais faltantes para `jarvis3/app.py`
- **`jarvis3/app.py`:** entrypoint único subindo `QApplication` na main thread + thread `asyncio` dedicada rodando `VoiceHost`, `JobRuntime`, `EventBus(loop)`, `SessionLedger`, `ProjectContextManager`, `ConfirmPolicy`, `HudRuntimeWiring` e shutdown coordenado (`RequestShutdown` → `cancel_all` → `VoiceHost.stop` → `QApplication.quit()`, sem `os._exit`).
- **`jarvis3/config/prompts/{system_core,mode_companion,mode_foreman}.md`:** prompts enxutos (exportáveis do AI Studio) + declarações de tools para o Gemini Live (`code_agent`, `project_context`, `web_research`, `agent_desktop`, `job_status`, `job_cancel`, `colab`).
- **`jarvis3/telemetry/local_metrics.py`:** gravador JSONL local (`data/telemetry/`) subscrito no `EventBus` registrando duração de job, reconnects/h e `barge_in_latency_ms`.
- **`SubmitUserText` no HUD (`bridge.py:728-745`):** quando o usuário digitar texto livre (`companion`) no `InputBar`, enviar ao Live via `safe_send_client_content` (hoje só grava no Ledger/log sem mandar ao modelo).

---

## 4. Checklist Pronto para P0.5

Ordem recomendada para minimizar retrabalho e destravar testes ponta a ponta progressivamente:

### Pré-passo P0.5a — Endurecimento rápido do núcleo (antes dos adapters reais)
- [ ] Passar `loop` para `EventBus` e `HotkeyManager` (callbacks `async` seguros de qualquer thread) e trocar `ptt` default de `SPACE` para `F8`/`RCTRL`.
- [ ] Corrigir `_interrupted` pós-barge-in, `tool_call_scope(len(frame.tool_calls))`, envio de mic durante `SPEAKING` em `speakers` e emissão de `voice_state_changed`/`user_said`/`jarvis_spoke` no `VoiceHost`.
- [ ] Corrigir `Narrator.flush_if_safe` (só marcar `announced=True` após `send_fn` confirmar envio) e restringir matching de `"cancela"`/`"status"` no `OrchestratorRouter`.
- [ ] Respeitar `enabled: false` no `AdapterRegistry.resolve()`, adicionar `threading.Lock` no `JobRuntime`, e publicar `backend` + `has_artifact`/`ContentReady`.
- [ ] Criar `jarvis3/orchestrator/confirm_policy.py` (Nível 0 livre / Nível 1 voz com TTL / Nível 2 `ConfirmBanner` fail-closed) + registrar `project_context` no `OrchestratorRouter`.

### Bloco 1 — `code_agent` real (Google-first + fallback Cursor)
- [ ] **Smoke test 1-shot (`DECISOES_ABERTAS.md` #1):** testar `pip install google-antigravity` + autenticação da conta Google AI Pro em modo read-only (`ask`). Registrar resultado objetivo (passou vs bloqueio de auth/licença).
- [ ] Implementar `jarvis3/adapters/code_agent/backend_antigravity.py`: `LocalAgentConfig` read-only para `ask`/`plan`, `CapabilitiesConfig()` para `edit`, streaming de `thoughts`/`tool_calls` → `job_progress` no HUD, cancelamento de task `asyncio`.
- [ ] Implementar `jarvis3/adapters/code_agent/backend_cursor.py`: portado de `jarvis2.0/Mark-LVI-main/actions/cursor_agent.py` usando `asyncio.create_subprocess_exec` (`Popen` cancelável matando árvore de processos no Windows via `taskkill /T /F` em cancel forçado), `agent.ps1` sem quebra de `\n\n`, recuperação de plano (`docs/PLANO-LAST-AGENT.md` / transcripts) e `ask_model: composer-2.5-fast`.
- [ ] Conectar `CodeAgentAdapter` ao `ProjectContextManager` (resolver `workspace_path` real; falhar sem `active_fallback` se projeto desconhecido) e exigir Nível 1 de `ConfirmPolicy` antes de `mode="edit"`.
- [ ] Testes `pytest`: `ask`/`plan`/`edit` (com mocks de subprocess/SDK), cancelamento real encerrando processo filho sem órfão, failover `antigravity` → `cursor`, lock exclusivo de 2 `edit`s no mesmo workspace.

### Bloco 2 — `web_research` fundido (`web_research` + `web_search`)
- [ ] Portar e fundir `actions/web_research.py` + `actions/web_search.py` em `jarvis3/adapters/web_research/` sob `BaseAdapter`.
- [ ] Incluir todos os modos: `search`, `research`, `news`, `price`, `compare` (absorvido de `web_search`) e `fetch_page`.
- [ ] Melhorias obrigatórias da Auditoria: `threading.Lock` também em `_cache_get`, circuit breaker 429 do Gemini Grounding, bloqueio SSRF em `fetch_page` (rejeitar `localhost`, `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `::1`), `Outcome.ask` para desambiguação de termo ouvido e emissão de `ContentReady` sanitizado (`unwrap_untrusted`) para o HUD.
- [ ] Testes `pytest` offline (HTTP/DDG/Grounding mockados): todos os 6 modos, cache concorrente com lock, bloqueio SSRF, circuito 429 e desambiguação `ask`.

### Bloco 3 — `agent_desktop` + Pipeline pt-BR real
- [ ] Implementar `WindowsPasteDriver` (`ctypes` Win32 `SendInput` `Ctrl+V`) em `jarvis3/ptbr/injector.py` com `restore_delay_s` padrão seguro (~`0.10 s` para Windows real) e restauração/limpeza quando `previous is None`.
- [ ] Portar `actions/agent_desktop.py` para `jarvis3/adapters/agent_desktop/` sob `BaseAdapter` com `resource_lock="desktop_ui"`.
- [ ] Melhorias obrigatórias da Auditoria: `set_value` usando `PtBrTextInjector` no fallback de campos rich (em vez de `agent-desktop --headed type` ASCII), `threading.Lock` no estado `_LAST`, regex `_COMBO` aceitando `-`/`_` (`page_up`, `volume-up`), confirmação via `ConfirmPolicy` **somente** em ações destrutivas (não em todo clique/Enter), bloqueio preservado de `JARVIS` e `Cursor.exe`.
- [ ] Testes `pytest` offline (CLI `agent-desktop` mockado): fluxo `list_windows` → `snapshot` → `set_value` com acentos pt-BR preservando `ORIGINAL_CLIP`, `CURSOR_USE_CLI`, lock `desktop_ui` e política de confirmação seletiva.

*(Após P0.5, a fatia final **P0.6** fecha o transporte `google-genai` real + `_mic_loop` + `app.py` + `prompts/` + `telemetry/local_metrics.py` para executar o **Dia Golden Path** completo por voz.)*

---

## 5. Top 10 Correções Pequenas (Apenas Listadas — Não Codificadas Agora)

| # | Severidade | Arquivo e Linhas | Problema Concreto | Correção Pontual |
| :---: | :---: | --- | --- | --- |
| **1** | Crítica | `jarvis3/voice/host.py:160-164, 307-351` | `interrupt()` não descarta frames `audio_pcm` já em trânsito no WebSocket após barge-in; fala cortada volta a tocar. | Adicionar flag `self._interrupted = True` em `interrupt()`, ignorar `frame.audio_pcm` em `process_frame()` enquanto ativa e limpar em `turn_complete`. |
| **2** | Crítica | `jarvis3/events.py:90-100` | Handlers `async` inscritos no `EventBus` são descartados silenciosamente quando `publish()` é chamado fora da thread `asyncio`. | Adicionar `attach_loop(loop)` no `EventBus` e agendar handlers `async` com `loop.call_soon_threadsafe(loop.create_task, ...)` quando fora da thread do loop. |
| **3** | Crítica | `jarvis3/voice/hotkeys.py:19, 145-189` | `_poll_loop` roda em `threading.Thread` e descarta callbacks `async`; além disso `"ptt": "SPACE"` captura a barra de espaço globalmente no Windows. | Trocar default `ptt` para `"F8"` (ou `RCTRL`) e aceitar `loop` em `HotkeyManager` para despachar corrotinas via `asyncio.run_coroutine_threadsafe`. |
| **4** | Alta | `jarvis3/voice/host.py:174-176` | Loop de múltiplos `tool_calls` no mesmo frame abre `tool_call_scope(1)` por item, zerando `inflight_tool_calls` entre chamadas ainda abertas. | Envolver o `for tc in frame.tool_calls` com um único `with self.live_client.tool_call_scope(len(frame.tool_calls)):`. |
| **5** | Alta | `jarvis3/orchestrator/narrator.py:184-228` + `voice/host.py:426-428` | Nudge é marcado como `announced=True` antes de `send_fn` confirmar entrega; se `safe_send_client_content` retornar `False`, o aviso se perde. | Fazer `_send_nudge` retornar `bool` (ou levantar se `False`) e só chamar `mark_announced` após confirmação de envio. |
| **6** | Alta | `jarvis3/voice/host.py:98, 162, 187, 228, 258-275` | `VoiceHost` não publica `voice_state_changed`/`user_said`/`jarvis_spoke` no `EventBus`, e envia PCM do mic durante `SPEAKING` no perfil `speakers` sem `in_tail`. | Centralizar transição em `_set_state()` publicando `voice_state_changed`; publicar `user_said`/`jarvis_spoke`; em `speakers` bloquear `send_realtime_audio` durante `SPEAKING`/`tail_until` salvo interrupção. |
| **7** | Alta | `jarvis3/hud/bridge.py:623-632, 728-754` | `_schedule_coro` usa `asyncio.run()` se sem loop (trava Qt); `SubmitUserText` não envia texto livre ao Live; `SelectProject` não passa pelo `ProjectContextManager`. | Logar/enfileirar em vez de `asyncio.run()` na thread Qt; encaminhar `SubmitUserText` `companion` ao `live_client.safe_send_client_content`; injetar `project_manager` opcional em `HudRuntimeWiring`. |
| **8** | Média-Alta | `jarvis3/orchestrator/router.py:98, 114, 237-250` | Matching amplo de `"cancela"` e `"status"` dispara falso positivo em frases normais de estudo/código, e `classify_utterance` muta `announced=True`. | Exigir frase curta ou contexto de comando explícito para `"cancela"`/`"status"` (evitando perguntas como *"o que é status"*), e mover `format_status_answer()` para execução, não classificação. |
| **9** | Média | `jarvis3/jobs/registry.py:146-186` + `jarvis3/jobs/runtime.py:169-225, 310-318` | `resolve()` ignora `enabled: false`; `job_started`/`job_done` não enviam `backend` e `has_artifact`; `_finalize_cancelled` hardcoda `"user_voice"` nas L208/252; `_jobs` sem lock. | Checar `enabled` em `resolve()`; emitir `backend` e `has_artifact` nos eventos; usar `record.cancel_reason`; proteger `_jobs`/`_order` com `threading.Lock`. |
| **10** | Média | `jarvis3/ptbr/injector.py:206, 238-239` + `jarvis3/hud/main_window.py:132-135` | `restore_delay_s=0.0` causa race de `Ctrl+V` no Windows real; `JobsPanel.open_artifact_requested` e `VoiceBar.ptt_toggled` não conectados no `HudMainWindow`. | Usar delay configurável (~`0.10 s`) no futuro `WindowsPasteDriver`; conectar `open_artifact_requested` e `ptt_toggled` no `HudMainWindow`. |
