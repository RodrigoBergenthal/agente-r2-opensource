# Jarvis 3.0 — Especificação de UI/UX Mínima (HUD 3.0)

**Data:** 2026-11-21  
**Base técnica:** [JARVIS_3.0_AUDITORIA_2.0.md](file:///c:/Users/Rodrigo%20Bergenthal/Desktop/Jarvis%203.0/docs/JARVIS_3.0_AUDITORIA_2.0.md) (§4.4 e §6) e `jarvis2.0/Mark-LVI-main/AGENTS.md`.  
**Decisões travadas aplicadas:**
- **Opção B:** `ui.py` (7.505 linhas / 324 KB) **não** é portado; o HUD 3.0 nasce novo e modular em `jarvis3/hud/`.
- **Avatar 3D:** **fora do P0** (sem rasterização 3D em CPU; eventual versão leve fica para P2+, se demandada).
- **Dashboard phone (`dashboard/`):** **adiado do P0** (se voltar em P1/P2, será serviço/container isolado do host de voz).
- **`code_agent` Google-first:** UI expõe backend `antigravity` (preferido) e `cursor` (fallback) sob o mesmo contrato visual de jobs.

---

## 1. Síntese do Diagnóstico da UI 2.0 (O que Sai)

Conforme diagnosticado em `docs/JARVIS_3.0_AUDITORIA_2.0.md` §6, o `ui.py` do 2.0 é 100% herdado do Mark LVI original: vitrine visual voltada a demo, sem visibilidade dos fluxos reais de voz + jobs. Tudo abaixo é **descartado no HUD 3.0**:

| Elemento do 2.0 | Evidência na Auditoria (§6 / §4.4) | Por que sai no 3.0 |
| --- | --- | --- |
| **Avatar 3D em CPU** (`core/avatar.py`, `avatar_mesh.py`, `viseme.py`, `face_model.obj`) | 468 vértices / ~1.000 triângulos rasterizados em CPU (`QPainter` + NumPy) com `_step` a 60 Hz e repaint a 30/20 Hz. | Compete por CPU/GIL na máquina de voz e não informa estado de jobs ou projeto. Fora do P0. |
| **Painel `SYS MONITOR` + selos falsos** (`ui.py:5477-5547`) | 5 barras (CPU/RAM/Rede/GPU/Temp) em polling contínuo + badges decorativos (`AI CORE ACTIVE`, `SEC CLEARED`, `PROTOCOL LVI`). | Ocupa ~25% da tela com ruído visual e polling constante. Telemetria de sistema vira consulta sob demanda (`system_status`). |
| **Typewriter 6 ms/char no `LogWidget`** (`ui.py:1041-1099`) | Timer contínuo imprimindo 1 caractere a cada 6 ms. | Atrasa artificialmente a leitura de respostas e planos longos apenas por estética retrô. |
| **`HueWheel` + `retheme_all_widgets`** (`ui.py:174-200, 1573-1665`) | Reescreve QSS de todos os widgets via `.replace()` de strings hex. | Cosmético, frágil e difícil de manter. Substituído por paleta escura única limpa e legível. |
| **`ClipboardPanel` automático** (`ui.py:3792-3876`) | Abre popup toda vez que qualquer texto ≥ 10 chars é copiado no Windows. | Intrusivo durante trabalho real de código e pesquisa. |
| **"Marching ants" 25 FPS no `FileDropZone`** | Repaint constante a 25 FPS apenas para borda animada. | Desperdício de CPU na thread Qt; basta destacar borda em `dragEnterEvent`. |
| **Player dual `QMediaPlayer` de YouTube** (`ui.py:4516-4631`) | Acoplamento pesado de mídia dentro da janela principal do HUD. | Fora do fluxo P0 de voz e produtividade. |
| **`ProvidersOverlay` (~1.100 linhas)** + 11 overlays manuais | Configuração de pipelines locais inativos no 2.0 + bugs de `QTimer.singleShot` em worker thread (`ui.py:2992, 3737`). | Substituído por Settings 3.0 enxutos em 4 grupos. |
| **`dashboard/` (controle remoto celular)** | FastAPI/Uvicorn embutido no `main.py`, login manual quebrado (`maxlength=6` vs chave 8 chars) e `/api/wake` órfão. | Adiado do P0. Quando/se retornar, roda isolado fora do processo de voz. |

---

## 2. Proposta HUD 3.0 Mínima

O HUD 3.0 é projetado exclusivamente para o que o Rodrigo olha de verdade durante uma sessão de voz: **estou sendo ouvido? qual projeto está ativo? o que está rodando em background e posso cancelar? a sessão Live está saudável? qual o plano/diff/pesquisa que não cabe só em áudio? há alguma ação destrutiva aguardando meu clique?**

### 2.1 Wireframe Textual (Layout Principal — 1 Janela Limpa)

```text
+--------------------------------------------------------------------------------------------------+
| [●] LISTENING  [|||||·····]  [Headset v]  [Mute F4] [Interrupt ESC] [PTT]   |  [⚙ Settings]      |
| Projeto: [📁 jarvis-3.0 (lock: livre) v]  |  Live: [● ONLINE | recon: 0 | ledger: ok | err: --]  |
+--------------------------------------------------------------------------------------------------+
| JOBS ATIVOS (2)                               | PAINEL DE CONTEÚDO  [Plano/Diff] [Pesquisa] [Mem]|
|-----------------------------------------------|--------------------------------------------------|
| #j-104  code_agent:antigravity   [RUNNING 18s]| ## Plano: refatorar Job Runtime                  |
|         Etapa: lendo jobs/runner.py           | 1. Criar fila com lock por workspace             |
|         [Cancelar]                            | 2. Emitir evento job_done único                  |
|-----------------------------------------------| ... (markdown / diff legível, links clicáveis)   |
| #j-103  web_research             [DONE    6s] |                                                  |
|         "comparativo SDK antigravity"         |                                                  |
|         [Abrir no Painel]                     |                                                  |
|-----------------------------------------------|--------------------------------------------------|
|                                               | LOG DA SESSÃO (sem typewriter)        [Limpar]   |
| (jobs concluídos recentes colapsam após 5min; | 12:14:02 Você: revisa o runner e cria um plano   |
|  máx. 10 itens visíveis com scroll limpo)     | 12:14:03 Jarvis: Iniciei o plano no job #j-104.  |
|                                               | 12:14:11 [sys] Job #j-103 concluído (web).       |
+--------------------------------------------------------------------------------------------------+
| [!] CONFIRMAÇÃO HUMANA NECESSÁRIA: Executar `shutdown /r /t 0` via computer_settings?            |
|     Origem: pedido de voz às 12:15:01  |  Timeout: 25s        [ Autorizar ]   [ Negar (ESC) ]    |
+--------------------------------------------------------------------------------------------------+
| [+] Solte arquivo/pasta aqui ou digite um comando...                                 [ Enviar ]  |
+--------------------------------------------------------------------------------------------------+
```

*(O `ConfirmBanner` `[!]` fica oculto no fluxo normal e só aparece ancorado acima da barra de input quando existe uma ação destrutiva aguardando autorização humana.)*

### 2.2 Especificação Funcional dos 6 Blocos

1. **(a) Barra de Estado da Voz (Topo — Linha 1)**
   - **Indicador vetorial leve (sem 3D):** ponto/pílula com cor e rótulo textual explícito para cada estado do Voice Host:
     - `LISTENING` (verde), `SPEAKING` (azul), `THINKING` (âmbar), `SLEEPING` (cinza), `MUTED` (vermelho), `RECONNECTING` (laranja).
   - **Medidor de nível de microfone:** barra horizontal simples (10–12 segmentos ou `QProgressBar` leve) alimentada por RMS do áudio de entrada com *throttle* de 15–20 Hz. Serve para validar instantaneamente se o mic certo está captando voz.
   - **Seletor rápido de perfil de áudio:** `Headset` (default P0 — barge-in agressivo < 200 ms) vs `Speakers` (conservador com `EchoGuard` calibrado).
   - **Controles imediatos:**
     - `Mute (F4)`: silencia captura local imediatamente.
     - `Interrupt (ESC)`: corta fala atual (drena playback ≤ 50 ms) e cancela turno no Live.
     - `PTT`: alterna ou segura Push-to-Talk quando o usuário não quer microfone aberto contínuo.

2. **(b) Badge de Projeto Ativo (Topo — Linha 2, Esquerda)**
   - Lê do `project_context` (`projects.json`) via evento `ProjectChanged`.
   - Exibe **nome do projeto ativo**, caminho resumido no tooltip e estado do **lock de workspace** (`livre` ou `em uso por #j-104`).
   - Clique abre seletor rápido dos projetos registrados (evita editar o repositório errado durante conversa rápida).

3. **(c) Indicador de Saúde da Sessão Live (Topo — Linha 2, Direita)**
   - Estado da sessão Gemini Live: `ONLINE` / `RECONNECTING` / `OFFLINE`.
   - Contadores e estado factual sem precisar abrir terminal:
     - Último reconnect (horário + contagem na sessão).
     - Estado do **Session Ledger**: `ok` / `restaurado (N eventos)` / `pendente fala`.
     - Última falha (ex.: `429 quota` ou `stall 75s`), clicável para abrir detalhe da mensagem de erro no log/painel.

4. **(d) Painel de Jobs Ativos (Coluna Esquerda)**
   - Alimentado exclusivamente pelos eventos do **Job Runtime** (`job_started`, `job_progress`, `job_done`, `job_failed`, `job_cancelled`).
   - Cada card mostra: `job_id`, `adapter:backend` (ex.: `code_agent:antigravity`, `code_agent:cursor`, `web_research`, `agent_desktop`, `hermes_squad`), status, tempo decorrido (timer único de 1 Hz na UI apenas quando há ≥ 1 job ativo), última mensagem de progresso curta e botão **`Cancelar`** (envia `CancelJobCommand(job_id)` ao Job Runtime).
   - Jobs concluídos mostram botão `Abrir` quando possuem artefato (plano, diff, research pack) para carregar no Painel de Conteúdo.

5. **(e) Painel de Conteúdo + Log Limpo + Input / Drop (Coluna Direita + Rodapé)**
   - **Painel de Conteúdo:** visualizador rico (Markdown renderizado em `QTextBrowser` somente leitura com links clicáveis) para:
     - Planos e diffs do `code_agent` (`antigravity` / `cursor`).
     - Resultados estruturados do `web_research` (fontes, comparativos, citações).
     - Revisões estruturadas (`show_review`: resumo + achados) e aba rápida **Memória** (listar/esquecer fatos da memória longa, substituindo o `MemoryOverlay` legado).
   - **Log da Sessão:** lista append-only sem typewriter (inserção imediata), buffer circular limitado (ex.: 500 linhas para manter memória constante), distinguindo visualmente `Você`, `Jarvis` e `[sys]` (eventos de job/reconnect).
   - **Input de texto + Drop simples:** campo de texto (`Enter` envia como turno de usuário ao Orchestrator; `Ctrl+K` foca o campo) + suporte a arrastar arquivo/pasta para anexar o caminho ao comando atual (sem animação 25 FPS; destaque estático de borda apenas durante `dragEnterEvent`).

6. **(f) `ConfirmBanner` Humano (Barreira Fora do LLM)**
   - Componente dedicado exclusivamente a ações classificadas como **destrutivas / alto impacto** pela política unificada de confirmação (`shutdown`, `restart`, `toggle_wifi`, deleções amplas ou ações críticas marcadas pela política).
   - O modelo **não** possui tool nem sinal para aprovar este banner; apenas o clique humano (`Autorizar` / `Negar`) ou timeout expirado (que nega por padrão — *fail-closed*) resolve a promessa pendente no Runtime.

### 2.3 Atalhos Essenciais

| Atalho | Escopo | Ação |
| --- | --- | --- |
| `F4` | Global (hotkey) / Janela | Toggle Mute do microfone |
| `ESC` | Global (quando falando) / Janela | Interrupt (barge-in imediato) ou negar `ConfirmBanner` ativo |
| Tecla configurável (ex.: `Right Ctrl` / `F8`) | Global (opcional) | Push-to-Talk |
| `Ctrl+K` | Janela | Focar barra de texto |
| `Ctrl+,` | Janela | Abrir/fechar Settings 3.0 |

---

## 3. Settings 3.0 Enxutos (Apenas 4 Grupos)

Os 11 overlays manuais e 2 drawers do 2.0 são consolidados em **um único diálogo/painel de Settings com 4 abas**, refletindo diretamente os arquivos `config/*.yaml` e o cofre de segredos local:

| Grupo (Aba) | Controles incluídos | Fonte de verdade |
| --- | --- | --- |
| **1. Áudio & Barge-in** | Seletor de Microfone e Saída (via `audio_devices`), ganho/volume, perfil default (**Headset** vs **Speakers**), sensibilidade de corte / `EchoGuard`, atalhos (`F4`, `ESC`, PTT) e **teste real de áudio** (botão *Testar Mic* grava 2 s e exibe pico RMS + reproduz no speaker selecionado; botão *Testar Speaker* toca tom curto calibrado). | `config/audio_profiles.yaml` |
| **2. Google AI Pro / OAuth / Drive** | Status da `GEMINI_API_KEY` (mascarada, botão validar/alterar gravando em `.env`/keyring), status OAuth Google (conta conectada + escopos mínimos opt-in), toggle de sync de memória fria/artefatos no Google Drive, e indicador somente-leitura do slot `colab` (`reservado — inativo no P0`). | `.env` / Windows Keyring + `config/settings.yaml` |
| **3. Equipas & `code_agent` YAML** | Seletor de backend preferido do `code_agent` (`antigravity` preferido, `cursor` fallback) com check de disponibilidade local (`google-antigravity` / `agent.ps1`), listagem das equipas configuradas (`code_repo`, `build_app`, `read_docs`, `home_automation`, `remote_compute`), botão *Abrir/Recarregar `config/teams.yaml`* com validação de schema antes de aplicar. | `config/teams.yaml` |
| **4. Preferências Gerais** | Modo inicial do Orchestrator (`Companion` / `Foreman`), normalização pt-BR, comportamento da janela (fixar no topo, iniciar minimizado), nível de log/telemetria local, e botão para abrir o gerenciador simples de Memória Longa (ver/esquecer fatos). | `config/settings.yaml` + memória local |

---

## 4. Arquitetura Qt Thread-Safe (Lições do `AGENTS.md` e Auditoria §4.4)

A estabilidade do HUD 3.0 depende de eliminar estruturalmente os 5 padrões de bug encontrados em `docs/JARVIS_3.0_AUDITORIA_2.0.md` §4.4 e documentados em `jarvis2.0/Mark-LVI-main/AGENTS.md`.

### 4.1 Topologia de Threads e Barramento Tipado

```text
+-----------------------------------+        pyqtSignal(UiEvent)         +-----------------------------------+
|  Asyncio Runtime Thread           |  =====(QueuedConnection)========>  |  Qt Main Thread (`jarvis3/hud/`)  |
|  (Voice Host, Orchestrator,       |                                    |  (único QApplication + Widgets)   |
|   Job Runtime, Session Ledger)    |  <===(run_coroutine_threadsafe)==  |  UiBridge + MainWindow            |
+-----------------------------------+        UiCommand (dataclass)       +-----------------------------------+
            |
            | subprocess / asyncio / container / thread pool
            v
+-----------------------------------+
|  Adapters & Tools                 |   PROIBIDO importar PyQt6 ou tkinter.
|  (zero acesso a widgets)          |   Emitem apenas eventos do Job Runtime / `outcome.*`.
+-----------------------------------+
```

- **Runtime → UI (`UiBridge(QObject)`):**
  - Expõe métodos finos e thread-safe (ex.: `emit_event(event: UiEvent)`) que apenas emitem um `pyqtSignal(object)` conectado com `Qt.ConnectionType.QueuedConnection` aos slots da `MainWindow`.
  - Contratos de eventos imutáveis (`@dataclass(frozen=True)`):
    - `VoiceStateChanged(state, profile, muted)`
    - `AudioLevelSample(rms_norm, ts_monotonic)` *(coalescido antes de emitir)*
    - `ProjectChanged(name, path, locked_by_job_id)`
    - `JobUpdated(job_id, adapter, backend, status, stage, started_at, has_artifact)`
    - `LiveHealthUpdated(status, reconnect_count, last_reconnect_ts, ledger_status, last_error)`
    - `ContentReady(kind, title, markdown_body, metadata)` *(substitui `show_content` e `show_review`)*
    - `LogAppended(ts, speaker, text, level)`
    - `ConfirmRequested(request_id, summary, source, timeout_s)`
- **UI → Runtime (`UiCommand`):**
  - A UI nunca chama diretamente métodos internos do Voice Host ou Job Runtime em outra thread.
  - Cada clique/atalho despacha um comando imutável (`ToggleMute`, `InterruptSpeech`, `SetAudioProfile`, `SelectProject`, `CancelJob`, `SubmitUserText`, `AttachPath`, `ResolveConfirm(request_id, approved)`, `ReloadConfig`, `RequestShutdown`) via `loop.call_soon_threadsafe(...)` ou `asyncio.run_coroutine_threadsafe(...)`.
- **Modo Headless (`NullUiBridge`):**
  - Toda a camada de runtime aceita um `UiBridge` nulo/stub sem PyQt6. Isso permite rodar testes `pytest` e depuração em CLI sem subir `QApplication`.

### 4.2 Regras Invioláveis de Concorrência (Zero Regressão §4.4)

1. **Zero criação/mutação de widgets fora da Qt Main Thread:** nenhum módulo fora de `jarvis3/hud/` pode importar `PyQt6`. Adapters não recebem referência a `QMainWindow` nem `player` monolítico — reportam progresso ao Job Runtime, que traduz para `UiEvent`.
2. **Zero `QTimer.singleShot` em worker threads Python:** proibido chamar `QTimer.singleShot(0, ...)` de `threading.Thread` (causa falha silenciosa sem Qt event loop, como em `ui.py:2992, 3737`). Toda travessia de thread usa `pyqtSignal` no `UiBridge`.
3. **Zero `QApplication.processEvents()`:** proibido em qualquer slot ou diálogo (elimina risco de reentrância e use-after-free de `ui.py:3654, 3680`). Operações demoradas (teste de áudio, validação de API key, reload de YAML) rodam no Runtime/worker e devolvem evento ao concluir.
4. **Zero leitura direta de widgets pela thread `asyncio`:** proibido padrões como `self.ui._win._ready` (`main.py:3325`). Estado de prontidão da janela é sinalizado por `threading.Event` no `UiBridge`.
5. **Zero `tkinter` em qualquer tool ou adapter:** elimina freezes/crashes com `QApplication` ativo (`actions/youtube_video.py:315`). Qualquer input adicional do usuário passa por `ConfirmBanner` ou prompt de texto no próprio HUD.
6. **Shutdown limpo sem `os._exit(0)`:** fechar a janela emite `RequestShutdown`, aguarda o Runtime drenar playback, gravar o flush final do Session Ledger e encerrar subprocessos/jobs (com timeout curto de segurança, ex. 3 s) antes de chamar `QApplication.quit()`.

### 4.3 Budget de CPU e Coalescência na Qt Main Thread

| Cenário | Budget alvo na Qt Main Thread | Mecanismo para garantir |
| --- | --- | --- |
| **Ocioso** (`SLEEPING` / `LISTENING` sem fala, 0 jobs ativos) | **< 1% CPU** | Zero timers contínuos de animação; UI 100% orientada a eventos. |
| **Ativo em voz** (`LISTENING` / `SPEAKING` com medidor de mic) | **< 3% CPU** | Coalescência de `AudioLevelSample` para no máximo **15–20 Hz** (descarta amostras intermediárias); zero rasterização 3D; zero typewriter. |
| **Jobs rodando em background** | **< 3% CPU** | Timer único de **1 Hz** só enquanto houver ≥ 1 job em estado `running` (para atualizar `elapsed_s`); logs agrupados em lote a cada 100 ms se houver burst. |

---

## 5. Estrutura Modular Proposta (`jarvis3/hud/`)

Em vez de 1 arquivo de 7.505 linhas, o HUD 3.0 é dividido em módulos pequenos (meta P0: **< ~1.200 linhas no total**):

```text
jarvis3/hud/
├── events.py          # Dataclasses imutáveis UiEvent e UiCommand (sem dependência PyQt6)
├── bridge.py          # UiBridge (pyqtSignal + dispatch para asyncio) e NullUiBridge (headless/testes)
├── theme.py           # Paleta escura única e QSS estático (sem HueWheel/retheme dinâmico)
├── main_window.py     # Composição da janela principal + atalhos + shutdown limpo
├── widgets/
│   ├── voice_bar.py   # Estado da voz, medidor RMS, perfil Headset/Speakers, Mute/Interrupt/PTT
│   ├── status_strip.py# Badge Projeto Ativo + Indicador Saúde Live/Ledger
│   ├── jobs_panel.py  # Lista de Jobs Ativos + botão Cancelar + timer 1 Hz sob demanda
│   ├── content_pane.py# Painel de Conteúdo (Markdown/diff/pesquisa/memória) + Log sem typewriter + Input/Drop
│   └── confirm_banner.py # Barreira humana fora do LLM para ações destrutivas
└── settings_dialog.py # Diálogo único com os 4 grupos (Áudio, Google/Drive, Equipas/YAML, Geral)
```
