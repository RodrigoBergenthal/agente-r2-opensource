# Jarvis 3.0 — Plano de Higiene, Corte, Fusão e Padrões de Qualidade

**Data:** 2026-11-21  
**Base técnica:** [JARVIS_3.0_AUDITORIA_2.0.md](file:///c:/Users/Rodrigo%20Bergenthal/Desktop/Jarvis%203.0/docs/JARVIS_3.0_AUDITORIA_2.0.md) (§2, §3, §4.4, §4.6 e §5).  
**Decisão travada:** **Opção B** — `jarvis2.0/Mark-LVI-main/` fica congelado como referência e fallback operacional; o Jarvis 3.0 nasce limpo em `jarvis3/` importando apenas peças selecionadas, refatoradas e testadas.

---

## 1. Plano de Corte e Fusão (Derivado da Matriz da Auditoria)

### 1.1 O que Morre Imediatamente (Proibido entrar em `jarvis3/`)

| Origem no 2.0 | Motivo objetivo do corte (Auditoria §2 / §3 / §4.6) | Substituto no 3.0 |
| --- | --- | --- |
| `core/llm_client.py`, `core/stt.py`, `core/tts.py`, `core/installer.py` | **Código morto do Mark XL** — 0 imports em todo o projeto. | Nenhum (removido). |
| `openclaw/*` (`agent.py`, `hands.py`, `server.py`, `__init__.py`) + `actions/openclaw_ui.py` | Experimento abandonado (`pywinauto`/`cua_driver`) sem nenhum import; `openclaw_ui.py` é stub vazio sem `TOOL`. | `agent_desktop` (UIA) + `browser_control` isolado. |
| `actions/dev_agent.py` (68 KB) + `core/code_checks.py` + `core/_smoke_harness.py` | Redundante com o fluxo de agente de código, ignora `projects.json` e carrega 68 KB de complexidade; `code_checks` e `_smoke_harness` só existem para ele. | `code_agent` (`antigravity` preferido / `cursor` fallback) + suíte `pytest`. |
| `actions/code_helper.py` (21 KB) | Síncrono e redundante com `code_agent` + visão do núcleo. | `code_agent` + `screen_processor`. |
| `actions/computer_control.py` | Redundante com `agent_desktop` + `computer_settings`; `pyautogui.typewrite` quebra acentos pt-BR e `focus_window` tem **command injection em PowerShell** (`AppActivate("{title}")`, auditoria §4.6). | `agent_desktop` com pipeline pt-BR + `computer_settings` (só OS). |
| `actions/desktop.py` | Duplica listagem/organização de `file_controller` sem `voice_confirm`, mais troca de wallpaper fora de prioridade. | `file_controller` (absorve `organize`). |
| `actions/weather_report.py` | Apenas abre Google em inglês no browser sem retornar texto para voz. | `web_research`. |
| `actions/flight_finder.py` | Fluxo quebrado (nativo + Playwright), moeda `USD` fixa, `sleep(5)` síncrono bloqueando thread. | `web_research` + `browser_control`. |
| `actions/youtube_video.py` | Abre `tkinter.simpledialog` em worker thread com Qt ativo (risco direto de freeze/crash, §4.4), `region="TR"` hardcoded e regex HTML frágil. | `web_research` (se transcript for necessário depois, nasce limpo sem `tkinter`). |
| `ui.py` (7.505 linhas) + `core/avatar.py`, `avatar_mesh.py`, `viseme.py`, `face_model.obj` | Monólito herdado do Mark LVI com avatar 3D rasterizado em CPU (60 Hz), `SYS MONITOR` decorativo, `HueWheel`, typewriter 6 ms e bugs de threading Qt (§4.4, §6). | HUD 3.0 mínimo (`jarvis3/hud/` — ver [JARVIS_3.0_UI_E_UX.md](file:///c:/Users/Rodrigo%20Bergenthal/Desktop/Jarvis%203.0/docs/JARVIS_3.0_UI_E_UX.md)). |
| `main.py` (3.376 linhas) + `memory/session_memory.py` (866 linhas) + `actions/_progress.py` | Monólito que bloqueia `_receive_audio` durante tools longas (§4.1), usa `os._exit(0)` (§4.2) e mantém 1 único slot `last_job` com regex hardcoded (`_shaped_plan_facts`). | Núcleo B (`voice/`, `orchestrator/`, `jobs/`, `ledger/`). |
| `memory/config_manager.py` + `config/api_keys.json` | Mistura segredos (API keys) com preferências de UI, áudio e providers no mesmo JSON. | `.env`/keyring (segredos) + `config/*.yaml` (configuração versionável). |
| Atalhos cegos em `actions/computer_settings.py` (`new_tab`, `refresh_page`, `close_window`) | Sobrepõem `browser_control` e `agent_desktop` com envio cego de teclas sem verificar janela alvo. | Mantém apenas ações reais de OS (volume, brilho, dark mode, energia/rede com `ConfirmBanner`). |
| Referência quebrada `plugins._whatsapp_core` em `actions/send_message.py:203` | Importa módulo inexistente e cai em automação cega com `sleep`. | Removida antes de qualquer port futuro de `send_message`. |

### 1.2 O que Funde (Eliminação de Duplicidades)

| Peças do 2.0 | Destino Único no 3.0 | Requisitos obrigatórios na fusão |
| --- | --- | --- |
| `actions/web_search.py` + `actions/web_research.py` | **`adapters/web_research`** | Absorver modo `compare`, helpers `_ddg_*`/`_gemini_search` e circuit breaker 429 (15 min); matar a tool duplicada `web_search`; adicionar `threading.Lock` no cache em disco e **bloqueio de SSRF** em `fetch_page` (recusar `localhost`, `127.0.0.0/8`, `::1`, RFC1918/link-local e redirects para IPs privados — §4.6). |
| `actions/desktop.py` (`organize`/`list`) + `actions/file_controller.py` | **`adapters/file_controller`** | Manter confinamento estrito em `Path.home()`, `send2trash`, `undo` e política de confirmação; tornar `find`/`disk_usage` assíncronos e canceláveis via Job Runtime. |
| `core/voice_confirm.py` + `core/confirm.py` | **`orchestrator/confirmation.py` (Política Única)** | Unificar os 3 níveis de risco: **baixo** (executa direto), **médio/mutante** (confirmação por voz com TTL curto e estado explícito no Ledger) e **destrutivo OS / alto impacto** (`ConfirmBanner` humano no HUD, fora do controle do LLM). |
| `core/action_loader.py` + `core/plugin_loader.py` | **`adapters/registry.py` (Registry Único)** | Um só mecanismo de descoberta e registro para adapters internos, equipas YAML (`hermes`, `openbot`, `docs_bot`) e slots futuros (`colab`), com lazy load real e contrato único `start/status/cancel/result` + `outcome.*` + `<<<UNTRUSTED>>>`. |
| `actions/reminder.py` *(avaliação P1)* | **Avaliar fusão com Google Calendar/Tasks** | Não portar `schtasks` automaticamente no P0; manter local só se o usuário optar por lembretes offline na decisão de P1. |

### 1.3 O que Fica Adiado (Fora do P0 — Sem Contaminar `jarvis3/`)

| Item do 2.0 | Status no 3.0 | Condição para voltar no P1/P2 |
| --- | --- | --- |
| **`dashboard/`** (`server.py`, `app.html`, `login.html`, `crypto-js.min.js`) | **Adiado P0** | Só ressuscitar se houver demanda real pelo celular, rodando **isolado em serviço/container separado** do Voice Host, já corrigindo `login.html` (`maxlength="6"` vs chave de 8 chars), conectando `/api/wake` e removendo `crypto-js.min.js` órfão. |
| **`providers/*`** (12 arquivos) | **Adiado P0** | Inativo no 2.0 (conta Google AI Pro cobre o núcleo). Manter interface limpa no Voice Host para plugar fallback offline no futuro sem carregar 12 arquivos mortos no P0. |
| **`actions/video_player.py`** | **Adiado** | Só se houver demanda explícita de mídia embutida; fora do escopo do HUD mínimo. |
| **`actions/game_updater.py`** (43 KB) | **Adiado** | Nicho Steam/Epic; pode virar adapter/plugin opcional pós-P1 sem pesar no núcleo. |
| **`actions/send_message.py`** | **Adiado (P1/P2)** | Portar apenas se WhatsApp/Telegram entrar no roadmap ativo, removendo `plugins._whatsapp_core` e `sleep` cego. |
| **Avatar visual leve** | **Adiado (P2+)** | Fora do P0. Se um dia retornar, nunca em rasterização 3D CPU na thread Qt. |

---

## 2. Ordem Segura de Limpeza e Isolamento (`jarvis2.0/` vs `jarvis3/`)

A regra central da Opção B é **construção limpa por admissão, nunca limpeza destrutiva no 2.0**:

1. **Congelar o 2.0 como referência somente leitura:**
   - `jarvis2.0/Mark-LVI-main/` e `Jarvis_base/Mark-LVI-main/` **não são editados nem apagados** durante a construção do P0/P1.
   - Enquanto o 3.0 não passar no aceite completo do P0, o 2.0 continua íntegro como fallback operacional e referência de comportamento.
2. **Nascer `jarvis3/` limpo do zero (zero `cp -r` de pastas antigas):**
   - Criar primeiro o esqueleto do Núcleo B (`voice/`, `orchestrator/`, `jobs/`, `ledger/`, `hud/`, `adapters/`, `ptbr/`, `config/`, `tests/`), com `.gitignore` estrito e `pytest` verde desde o commit 1.
3. **Portar 1 peça por vez seguindo a ordem da Auditoria §5 (Top 10 Ports):**
   - Cada peça portada passa por um **checklist de admissão obrigatório** antes de ser considerada pronta:
     - [ ] Contrato de job (`start/status/cancel/result`) e retorno padronizado em `outcome.*` com `<<<UNTRUSTED>>>` para dados externos.
     - [ ] Zero bloqueio do loop Gemini Live (trabalho > 500 ms roda no Job Runtime).
     - [ ] Locks explícitos em qualquer estado compartilhado/arquivo (`projects.json`, cache em disco, último snapshot).
     - [ ] Escrita pt-BR passando pelo pipeline único (NFC/acentos → clipboard/Unicode), zero `pyautogui.typewrite` ASCII.
     - [ ] Zero import de `PyQt6` ou `tkinter` fora de `jarvis3/hud/`.
     - [ ] Lazy import de dependências pesadas.
     - [ ] Pelo menos 1 smoke test automatizado em `tests/` passando offline.
4. **Arquivar `jarvis2.0/` apenas após validação P0:**
   - Somente quando `jarvis3/` cumprir 100% dos critérios de aceite do P0 ("Dia Golden Path") em uso real, `jarvis2.0/` pode ser movido para arquivo histórico/tag git ou removido do workspace ativo.

---

## 3. Padrões de Higiene Obrigatórios no Jarvis 3.0

### 3.1 Lazy Loading Real

- **Regra:** O boot do Jarvis 3.0 só pode importar módulos leves da stdlib, `PyQt6` (apenas no processo/módulo `hud/`), cliente mínimo de áudio/Live e YAML/validação de config.
- **Proibido no top-level de boot ou no `AdapterRegistry`:** `playwright`, `mss`, `PIL`/`Pillow`, `numpy` (fora de áudio se necessário), `psutil`, `yt_dlp`, `openwakeword`, SDKs pesados de Google Drive/Workspace ou `google-antigravity` antes de serem chamados.
- **Mecanismo:** O `AdapterRegistry` carrega apenas metadados leves (`name`, `description`, `parameters_schema`, `entrypoint = "jarvis3.adapters.web_research:WebResearchAdapter"`). O `importlib.import_module` só acontece na primeira chamada real ao adapter (`start()`), com cache da classe carregada.
- **Benefício mensurável:** startup previsível e rápido; uma dependência opcional ausente (ex.: `docker` ou `google-antigravity`) degrada apenas aquele adapter com mensagem clara, sem quebrar o boot da voz.

### 3.2 Separação Estrita de Segredos vs Configuração

O anti-padrão `config/api_keys.json` do 2.0 é abolido definitivamente.

| Classe de dado | Onde vive no 3.0 | Versionado no Git? | Vai para o Google Drive? |
| --- | --- | :---: | :---: |
| **Segredos** (`GEMINI_API_KEY`, client secret / refresh tokens OAuth Google, tokens HTTP/WS de Hermes/OpenBot) | `.env` local (na raiz de `jarvis3/`, no `.gitignore`) e/ou **Windows Credential Manager (`keyring`)** | **NUNCA** | **NUNCA** |
| **Configuração estrutural** (perfis de áudio, `teams.yaml`, backend preferido `code_agent`, timeouts, limites de retry) | `config/settings.yaml`, `config/teams.yaml`, `config/audio_profiles.yaml` (referenciando segredos apenas por nome de env var, ex.: `token_env: HERMES_API_TOKEN`) | **SIM** (templates `.example.yaml` + config limpa) | Opcional (sem segredos) |
| **Estado de runtime e artefatos** (Session Ledger, cache web, planos/diffs temporários, telemetria local) | `.jarvis_runtime/` (no `.gitignore`) | **NUNCA** | Apenas artefatos/memória fria explicitamente permitidos pelo sync |

- **Redação automática de logs:** o logger central mascara padrões de chaves/tokens (`AIza...`, `Bearer ...`, valores carregados de `.env`) antes de gravar em arquivo ou enviar ao HUD.
- **Fail-fast em config inválida:** arquivos YAML são validados na carga contra schema explícito (Pydantic ou dataclasses validadas); erro de sintaxe mostra mensagem objetiva no HUD/console sem derrubar a sessão silenciosamente.

### 3.3 Smoke Tests Obrigatórios com `pytest`

No 3.0, `core/_smoke_harness.py` e `core/code_checks.py` dão lugar a uma suíte `tests/` padrão em **`pytest`**, executável offline em **< 15 segundos** (sem microfone físico, sem abrir janelas reais, sem chamar APIs pagas):

| Grupo de Teste (`tests/`) | O que valida de forma determinística |
| --- | --- |
| `tests/test_job_runtime.py` | Ciclo `start` → `status` → `cancel` → `result`; cancelamento real encerra subprocesso filho; lock por workspace serializa dois `edit` no mesmo repo mas permite paralelo em repos diferentes; emissão de **nudge único** ao finalizar. |
| `tests/test_session_ledger.py` | Escrita append-only atômica (sem truncar JSON em falha); flags `awaiting_speak` e `awaiting_user`; reconstrução determinística do resumo pós-reconnect sem regexes frágeis. |
| `tests/test_confirmation_policy.py` | Classificação correta dos 3 níveis (baixo risco / voz / `ConfirmBanner`); expiração de timeout nega por padrão (*fail-closed*); LLM não consegue auto-aprovar ação destrutiva. |
| `tests/test_ptbr_pipeline.py` | Normalização NFC e preservação integral de acentos/cedilha (`á, é, í, ó, ú, ã, õ, ç, ê, ô`) em strings curtas (< 20 chars) e longas. |
| `tests/test_adapters_smoke.py` | Contrato `outcome.*` + wrapper `<<<UNTRUSTED>>>` em `web_research`, `project_context` (com lock e sem fallback silencioso para projeto inexistente), `code_agent` (mock de `antigravity` e `cursor` atrás do mesmo contrato) e **bloqueio SSRF** em `web_research.fetch_page` (`127.0.0.1`, `169.254.169.254`, `192.168.x.x`). |
| `tests/test_hygiene_guards.py` | **Guarda estática (AST/regex) sobre `jarvis3/`:** falha automaticamente se (1) qualquer arquivo fora de `jarvis3/hud/` importar `PyQt6`, (2) qualquer arquivo importar `tkinter`, (3) existir `QApplication.processEvents`, (4) existir `os._exit`, (5) existir `QTimer.singleShot` fora da Qt Main Thread, ou (6) algum `.yaml` em `config/` contiver padrão de chave literal (`AIza`, `sk-`, `ghp_`). |

### 3.4 Política de Docs Únicos (Anti-Proliferação)

Para evitar a poluição observada no 2.0 (arquivos soltos como `docs/PLANO-LAST-AGENT.md`, múltiplos `PLANO-*.md` e notas sobrepostas):

1. **Documentos canônicos fixos em `docs/`:** apenas os documentos oficiais da especificação (`JARVIS_3.0_AUDITORIA_2.0.md`, `JARVIS_3.0_ARQUITETURA.md`, `JARVIS_3.0_CONTRATO_EQUIPES.md`, `JARVIS_3.0_GOOGLE_E_INFRA.md`, `JARVIS_3.0_UI_E_UX.md`, `JARVIS_3.0_HIGIENE.md`, `JARVIS_3.0_ROADMAP.md`, `JARVIS_3.0_DECISOES_ABERTAS.md`) e um `README.md` na raiz do `jarvis3/`.
2. **Atualização in-place:** mudanças de arquitetura, contrato ou decisão atualizam o documento canônico correspondente — **nunca** criar `*_V2.md`, `*_FINAL.md` ou `PLANO-<data>.md` no repositório.
3. **Artefatos de execução fora de `docs/`:** planos gerados pelo `code_agent`, diffs e *research packs* são gravados em `.jarvis_runtime/artifacts/<job_id>/` (ignorado pelo git) e exibidos no Painel de Conteúdo do HUD (ou sincronizados ao Drive quando habilitado), mantendo `docs/` permanentemente limpo.
