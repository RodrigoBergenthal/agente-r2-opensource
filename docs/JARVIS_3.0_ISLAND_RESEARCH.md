# Jarvis 3.0 — Dynamic Island Research (Fase 0)

**Data:** 2026-11-21  
**Escopo:** Research obrigatória antes da implementação do MVP da Dynamic Island (Coucou-inspired) em `jarvis3/hud/`.  
**Status:** Concluído — pronto para liberar implementação MVP em PyQt6 in-tree.

---

## A) Análise da Referência Primária: Coucou (`Louis-CFM/coucou`)

- **Repositório:** https://github.com/Louis-CFM/coucou
- **Arquitetura multiplataforma real:**
  - **macOS:** Nativo em **Swift 6 / SwiftUI** (zero dependências de terceiros), ancorado diretamente no notch físico via painel flutuante.
  - **Windows / Linux:** Build separado em **Tauri 2** (backend Rust + frontend web em `windows/`). No Linux usa `gtk-layer-shell` para ancorar no topo da tela; no Windows opera como janela overlay no topo.
  - **IPC e privacidade:** Local-first sem telemetria em nuvem; hooks de coding agents (Claude Code, Codex, Cursor, Gemini CLI) falam com o app via **named pipes** (Windows) ou **Unix sockets** (macOS/Linux), com segredos nos keychains nativos do OS.
- **UX de Agent Activity + Approvals + Mascote (Mochi):**
  - **Presença ambiente:** Cápsula compacta no topo que evita o modelo "dashboard cheio"; o usuário permanece no editor/terminal.
  - **Mochi (mascote soft squircle):** Personagem minimalista que reage ao estado dos agentes (olhos/expressões, resposta a interação), comunicando estado sem poluição textual.
  - **Activity & Approve na ilha:** Exibe pílulas de status em tempo real e expande sob demanda para prompts de permissão (`Allow` / `Deny` / `Always`), além de aceitar contexto via drag-and-drop.
- **Licença real (Split License — atenção crítica):**
  - **Código-fonte (`LICENSE`):** **MIT** — permite estudar, adaptar padrões conceituais e reutilizar ideias arquiteturais.
  - **Assets e marca (`LICENSE-ASSETS.md`):** **Proprietários** (exclusivos do autor Louis Raillé) — proíbe redistribuir ou reutilizar os nomes **"Coucou"** / **"Mochi"**, design/animações/expressões do personagem, ícones e SFX sem permissão escrita.
  - **Regra para o Jarvis 3.0:**
    - **Reusar (padrão conceitual):** top-center ambient pill, mascote squircle expressivo ligado a estado, expansão curta para logs/status, aprovação inline fail-closed.
    - **NÃO fazer:** vendorar o repo Coucou, copiar código Tauri/Swift wholesale, nem reusar nome/arte/assets do Mochi.
- **Conclusão explícita:** **Reimplementar 100% em PyQt6** dentro de `jarvis3/hud/` com identidade própria do Jarvis (squircle + olhos leves via `QPainter`/SVG), preservando `jarvis3/hud/events.py` e `bridge.py`.

---

## B) Benchmark: Windows Dynamic Islands / Always-on-Top Pills (5 Referências)

| Projeto & URL | Stack | Resumo (1 linha) | Prós para Jarvis 3.0 | Contras para Jarvis 3.0 |
| --- | --- | --- | --- | --- |
| **Coucou** — https://github.com/Louis-CFM/coucou | SwiftUI (macOS) / Tauri 2 + Rust (Win/Linux) | Companion ambient no notch/topo com mascote (Mochi) que monitora coding agents e aprova permissões inline. | Melhor referência de UX para agentes + approve-from-island + minimalismo ambient. | Stack Tauri/Rust paralelo; assets/mascote têm licença proprietária (`LICENSE-ASSETS.md`). |
| **d-island** — https://github.com/H7gamer/d-island | C# / WPF (.NET 8) | Pill/notch nativa no Windows 10/11 com mídia, timers, notificações, file shelf e efeitos translúcidos. | Prova que overlay top-center nativo sem WebView roda leve no Windows com múltiplos formatos (pill/notch). | Stack .NET/WPF externo ao ecossistema Python do `jarvis3`; foco em widgets utilitários/mídia, não agentes. |
| **PILLAR** — https://github.com/warpirate/pillar-dynamic-island-for-windows | Tauri + React + Rust | Dynamic Island para Windows com mídia, métricas de sistema, mixer de volume e assistente de IA. | Bom exemplo de layout expandido limpo e transições pill ↔ card no Windows. | Exige runtime Tauri/WebView2 + bridge IPC extra; tende a virar mini-dashboard. |
| **DynamicBar** — https://github.com/fanrsd/dynamicbar | Tauri 2 + Rust + React 19 | Barra/pill de atividades ao vivo (mídia, toasts, bateria, controles rápidos) ancorável no topo/base no Windows. | Referência útil de ergonomia de bordas clicáveis vs click-through e histórico compacto. | Mais uma stack Tauri/React paralela; foco em hardware/OS controls em vez de voz + jobs. |
| **WinIsland** — https://github.com/adityasrivastava5098/WinIsland | Electron + Vite | Cápsula minimalista always-on-top para mídia no Windows com suporte multi-monitor. | Mostra simplicidade de cápsula fixa multi-monitor. | Overhead alto de RAM/CPU do Electron (Chromium), incompatível com orçamento leve e Opção B. |

---

## C) Padrões PyQt6 / Qt6 para Pill Frameless Translucent `Tool` no Windows

1. **Window Flags e Translucidez:**
   - Flags recomendadas: `Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool`.
     - `Tool` mantém a pill fora da barra de tarefas e do Alt+Tab.
   - Atributo: `self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)` para cantos arredondados reais sem fundo retangular opaco.
2. **DWM & Sombras no Windows:**
   - Combinar `FramelessWindowHint` + `WA_TranslucentBackground` remove a moldura Win32 e desativa a sombra nativa do DWM.
   - **Evitar** `DwmExtendFrameIntoClientArea` com filtros `nativeEvent` no MVP (frágil com cantos pill + DPI scaling + offscreen tests).
   - **Padrão recomendado:** janela raiz transparente com margem externa leve (`8–12px`) + container interno pintado em `QPainter` (borda sutil `PALETTE["border"]` e preenchimento `#161D26` com alta opacidade) + `QGraphicsDropShadowEffect` opcional no container interno (ou halo leve no `paintEvent`, ainda mais barato em CPU).
3. **Hit-Test, Hover Expand e Não-Roubo de Foco:**
   - Usar `Qt.WidgetAttribute.WA_ShowWithoutActivating` antes do `show()`. No Windows, reforçar no `showEvent` / exibição passiva com `ShowWindow(hwnd, SW_SHOWNOACTIVATE=4)` via `ctypes` (guardado por `sys.platform == "win32"` e ignorado em `offscreen`) para garantir que expandir por hover ou chegada de `JobUpdated`/`ConfirmRequested` **nunca roube foco** do editor/app ativo.
   - Manter a geometria da janela justa ao tamanho atual da pill (colapsada vs expandida) em vez de uma janela transparente gigante — assim o restante do topo da tela continua naturalmente clicável sem precisar alternar `WS_EX_TRANSPARENT`.
   - Usar debounce curto de hover (ex.: 120ms para abrir, 250ms para recolher) e **travar aberto** enquanto houver `ConfirmRequested` ativo.
4. **Posicionamento Top-Center e Multi-Monitor:**
   - Calcular posição via `screen = QGuiApplication.primaryScreen()` → `geo = screen.availableGeometry()`:
     - `x = geo.x() + (geo.width() - self.width()) // 2`
     - `y = geo.y() + top_margin` (ex.: `6–8px`).
   - Conectar `screen.availableGeometryChanged` e `QGuiApplication.primaryScreenChanged` para reposicionar automaticamente após troca de escala DPI/monitor.
   - **Escopo MVP:** monitor primário por padrão (documentar suporte multi-monitor/seletor de tela como evolução pós-fatia 1).
5. **Orçamento de CPU (`<1%` idle / `≤3%` ativo):**
   - **Zero `QTimer` constante de 60fps.** Toda atualização de estado deve ser 100% orientada a eventos (`QtUiBridge.event_received` via `QueuedConnection`).
   - `AudioLevelSample` já é throttled no `HudRuntimeWiring` (`audio_level_interval_s=0.05`, 20Hz); só repintar o indicador/olhos do mascote quando `VoiceStateChanged` mudar ou quando o delta de RMS for perceptível durante `LISTENING`/`SPEAKING`.
   - Transições de expand/collapse via `QPropertyAnimation` curta (`150–200ms`, `OutCubic`) que para completamente ao finalizar. Em `IDLE`/`SLEEPING`, zero timers ativos.
6. **Riscos (R6) e Mitigações:**
   - **Focus steal vs barge-in:** exibição passiva com `WA_ShowWithoutActivating` + `SW_SHOWNOACTIVATE`; apenas cliques explícitos em `Autorizar`/`Negar`/`Cancelar` interagem com a ilha. Atalhos globais/voz continuam funcionando sem exigir foco na pill.
   - **`agent_desktop` self-exclude:** definir `windowTitle` / `objectName` identificáveis (`JarvisIslandShell`) e, opcionalmente no Windows, aplicar `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)` configurável se `agent_desktop` capturar screenshots da tela toda.
   - **Click-through e margem morta:** redimensionar a janela junto com a pill (`fixedSize` colapsada / expandida) + `WA_TransparentForMouseEvents` apenas em labels decorativos internos.
   - **Testabilidade CI (`QT_QPA_PLATFORM=offscreen`):** isolar qualquer chamada `ctypes.windll.user32` atrás de guarda `sys.platform == "win32"` + checagem de plataforma Qt (`QGuiApplication.platformName() == "windows"`).

---

## D) Recomendação de Stack para `jarvis3` (Encaixe na Opção B)

- **Decisão:** **PyQt6 in-tree em `jarvis3/hud/`** (rejeitando Tauri, Electron ou WPF paralelo).
- **Justificativa técnica:**
  1. **Reuso direto dos contratos existentes:** `jarvis3/hud/events.py` (puro Python, zero Qt) já possui todos os eventos/comandos necessários para a fatia 1: `VoiceStateChanged`, `AudioLevelSample`, `JobUpdated`, `LiveHealthUpdated`, `LogAppended`, `ConfirmRequested`, `ConfirmResolved` → `ResolveConfirm`, `CancelJob`, `ToggleMute`, `InterruptSpeech`.
  2. **Thread-safety e wiring prontos:** `QtUiBridge` (`QueuedConnection`) + `HudRuntimeWiring` + `NullUiBridge` já conectam `EventBus`, `JobRuntime` e `ConfirmPolicy` (fail-closed) sem duplicar IPC (pipes/websockets).
  3. **Opção B preservada:** zero runtime paralelo (sem Rust/Node/WebView2/Chromium), zero avatar 3D, `HudMainWindow` preservado intacto como fallback via toggle/hotkey, e `jarvis2.0/` permanece congelado.
  4. **Manutenção e testes:** mesma suíte `pytest` com `QT_QPA_PLATFORM=offscreen` e mesma paleta estática (`jarvis3/hud/theme.py` — `PALETTE`, sem `HueWheel`).

---

## E) Arquitetura Sugerida para os Workers do MVP (Fatia 1)

- `jarvis3/hud/widgets/mascot_widget.py` — `MascotWidget` (`QPainter` squircle + olhos suaves ligados a `VoiceStateChanged` + pulso leve opcional por `AudioLevelSample`, zero timer em `IDLE`).
- `jarvis3/hud/island_window.py` — `IslandWindow` (`FramelessWindowHint | WindowStaysOnTopHint | Tool`, `WA_TranslucentBackground`, `WA_ShowWithoutActivating`), top-center no monitor primário, modo compacto (mascote + status voz + contador de jobs) e expandido (hover / `ConfirmRequested` com `Autorizar`/`Negar` → `ResolveConfirm`, strip de jobs ativos + `Cancelar` → `CancelJob`, 1 linha `LiveHealthUpdated`, tail coalescido de `LogAppended`, botão/hotkey para abrir `HudMainWindow`).
- `jarvis3/hud/theme.py` — estender QSS/constantes da pill usando `PALETTE` existente.
- `jarvis3/hud/main_window.py` — manter `HudMainWindow` como fallback e permitir toggle/launcher coordenado com a ilha sem quebrar `RequestShutdown`.

---

## F) Pós-MVP (2026-11-21)

- **Campo:** Fatia 1 **FIELD OK** (Rodrigo: *"muito bom"*). Coucou-parity extras (agent ticker, richer approve UX, etc.) = later / on-demand.
- **Teste conhecido:** `test_confirm_inline_lock_approve_deny_resolved_and_fail_closed_timeout` pode ser **flaky** em `QT_QPA_PLATFORM=offscreen` — não bloqueia ship; investigar só se falhar de forma consistente.
