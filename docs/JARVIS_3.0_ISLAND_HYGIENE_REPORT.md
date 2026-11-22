# Jarvis 3.0 — Island Hygiene Audit Report

**Data:** 2026-11-21  
**Escopo:** Auditoria pós-MVP da Dynamic Island (Fatia 1), correção determinística do flaky `test_confirm_inline_*` e patches mínimos de higiene. Sem redesign visual e sem Coucou-parity (mantido **deferred / sob demanda**).

---

## 1. Findings por arquivo (7 alvos A–G, board `#133`)

- **A. `jarvis3/hud/island_window.py`**
  - **OK:** Flags/atributos corretos (`FramelessWindowHint | WindowStaysOnTopHint | Tool`, `WA_TranslucentBackground`, `WA_ShowWithoutActivating` + fallback Win32 `SW_SHOWNOACTIVATE` protegido por `platformName() == "windows"`). Único `QTimer` (1Hz `_confirm_timer`), ativo apenas com confirmação pendente; zero timers 60fps/idle; jobs live/`CancelJob`, Live health, hover-expand/click-pin, `LogAppended` (deque 8, sem typewriter) e lock de colapso em confirmação OK.
  - **BUG (causa-raiz do flaky):** `_confirm_timer` usava `Qt.TimerType.CoarseTimer` (tolerância ±5% = até 50ms adiantado no Windows) com `int(math.ceil(self._confirm_deadline - time.monotonic())) <= 0`. Um tick adiantado poucos ms fazia `ceil(+0.0023) == 1`, adiando o fail-closed em +1s inteiro. Além disso, `_apply_confirm_requested` não reiniciava a fase do timer quando já ativo (`if not isActive()`).
  - **SMELL (menor):** `app.primaryScreenChanged` conectado em `_connect_screen_signals()` não era desconectado em `closeEvent()`.
- **B. `jarvis3/hud/widgets/mascot_widget.py`**
  - **OK:** 100% event-driven (`QPainter` puro com `try/finally: painter.end()`), zero `QTimer`, zero assets/3D. Cobre todos os estados (`IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `MUTED` + override `muted=True`) e evita paint storm com early-return em no-op e `_AUDIO_EPSILON = 0.03` (repinta áudio apenas em `LISTENING`/`SPEAKING` não-mutado).
- **C. `jarvis3/hud/theme.py`**
  - **OK:** `ISLAND_STYLESHEET` estático, dark, escopado por `#DynamicIsland*` e propriedades dinâmicas (`expanded`, `confirmPending`), sem `HueWheel` ou retheming dinâmico; concatenado a `HUD_STYLESHEET` e exportado em `__all__`.
- **D. `jarvis3/hud/main_window.py`**
  - **OK:** `HudMainWindow` intacto (6 blocos + `QueuedConnection` + `toggle_island_requested` em `Ctrl+Shift+H`); `create_hud_shell` compartilha 1 `QtUiBridge` com toggle bidirecional; `launch_hud` respeita `mode` com teardown limpo.
  - **SMELL (menor):** `logger = logging.getLogger(__name__)` estava no meio dos imports (L39, nit PEP 8).
- **E. `jarvis3/app.py`**
  - **OK:** `--hud-mode {island,full}` (default `"island"`) wired em `_parse_args` e `main()` via `importlib.import_module("jarvis3.hud.main_window")` lazy com fallback headless; zero import de `PyQt6`.
- **F. `jarvis3/hud/bridge.py` + `jarvis3/hud/events.py`**
  - **OK:** `events.py` 100% Python puro (`@dataclass(frozen=True)`); `QtUiBridge` usa `pyqtSignal(object)` com `Qt.ConnectionType.QueuedConnection` na ilha e no `HudMainWindow`; `NullUiBridge` 100% headless; `HudRuntimeWiring` com throttle 50ms em `AudioLevelSample` e `CancelJob`/`ResolveConfirm` via `run_coroutine_threadsafe`.
- **G. `jarvis3/tests/test_hud_island.py`**
  - **OK:** Cobertura completa dos contratos da ilha (exports, flags/posição, mascote/áudio, jobs/cancel, live health, confirm inline/lock/timeout, hover/log tail, toggle island↔full, modo full e CLI).
  - **BUG (flaky):** `test_confirm_inline_lock_approve_deny_resolved_and_fail_closed_timeout` esperava `_drain_qt_events(1250)` para um timeout de `1.0s`, falhando sempre que `CoarseTimer` adiantava o 1º tick em poucos ms.

---

## 2. Hygiene Checklist (10/10 PASS)

1. **PyQt6 isolado em `jarvis3/hud/`:** PASS (0 imports fora de `hud/` e `tests/`).
2. **Zero `processEvents` em produção:** PASS (0 ocorrências).
3. **Zero `QTimer` contínuo (apenas countdown ativo):** PASS (`_confirm_timer` 1Hz só com confirm pendente; `JobsPanel._elapsed_timer` 1Hz pré-existente só com job ativo).
4. **ConfirmPolicy fail-closed:** PASS (timeout `<= 0.05s` via `PreciseTimer`, Escape e lock de colapso validados).
5. **WA flags:** PASS (`WA_TranslucentBackground`, `WA_ShowWithoutActivating` + fallback Win32 protegido).
6. **CPU budget:** PASS (0 timers em idle, `_AUDIO_EPSILON=0.03`, throttle 50ms na bridge, log tail 8 linhas sem typewriter).
7. **Thread-safety:** PASS (`QueuedConnection`, dataclasses frozen, `run_coroutine_threadsafe`, `ready_event`).
8. **Opção B (fallback `HudMainWindow` + headless intactos):** PASS.
9. **Zero secrets no repo:** PASS (`test_hygiene_p01.py` 6/6).
10. **`jarvis2.0/` intacto:** PASS (`git status --short jarvis2.0/` vazio).

---

## 3. Fix do Flaky `test_confirm_inline_*` (Antes / Depois)

- **Antes:** `test_confirm_inline_lock_approve_deny_resolved_and_fail_closed_timeout` passava isolado, falhava na suíte completa na L325 (`assert island.has_pending_confirm is False`) e reproduzia 1/6 vezes em probe dedicado (`run 1: pending=True ticks=[(0.0023, 1)]`). Causa: `CoarseTimer` disparava 2.3ms antes do deadline de `1.0s` → `math.ceil(0.0023) == 1` → próximo tick só em ~2.0s, além da janela fixa `_drain_qt_events(1250)`.
- **Depois:** `PreciseTimer` + reinício incondicional da fase + limiar `delta <= 0.05` + `clock` injetável em `DynamicIslandWindow` + espera limitada com polling curto (até 2.0s em passos de 50ms) no teste real + novo teste determinístico `test_confirm_inline_deterministic_clock_fail_closed`.
- **Evidência:** **5/5 PASS** consecutivos em loop no `island_fixer` (0% flaky) + verificação limpa na etapa final (abaixo).

---

## 4. Patches Mínimos Aplicados (`#134` / `#136`, 3 arquivos, `+62/-12`)

- `jarvis3/hud/island_window.py` (`+17/-7`):
  - Parâmetro opcional `clock: Callable[[], float] | None = None` em `DynamicIslandWindow.__init__` (default `time.monotonic`).
  - `self._confirm_timer.setTimerType(Qt.TimerType.PreciseTimer)`.
  - `_apply_confirm_requested`: chama `self._confirm_timer.start()` incondicionalmente.
  - `_on_confirm_tick`: calcula `delta = self._confirm_deadline - self._clock()` e dispara fail-closed quando `delta <= 0.05`.
  - `closeEvent`: desconecta `app.primaryScreenChanged` com `try/except (TypeError, RuntimeError)`.
- `jarvis3/tests/test_hud_island.py` (`+44/-2`):
  - Substituído `_drain_qt_events(1250)` por espera limitada (até 2.0s em passos de 50ms saindo assim que `not island.has_pending_confirm`).
  - Adicionado `test_confirm_inline_deterministic_clock_fail_closed` com `clock` injetado validando `PreciseTimer`, decremento exato e fail-closed em `delta=0.04 <= 0.05`.
- `jarvis3/hud/main_window.py` (`+2/-2`):
  - Movido `logger = logging.getLogger(__name__)` para abaixo dos imports (PEP 8).

---

## 5. Validação Final (`QT_QPA_PLATFORM=offscreen`)

| Escopo | Comando | Resultado |
| --- | --- | --- |
| Isolado (`confirm_inline`) | `py -m pytest jarvis3/tests/test_hud_island.py -k test_confirm_inline -v` | **2 passed, 9 deselected in 1.47s** |
| Arquivo da ilha | `py -m pytest jarvis3/tests/test_hud_island.py -v` | **11 passed in 2.17s** |
| Higiene P0.1 | `py -m pytest jarvis3/tests/test_hygiene_p01.py -v` | **6 passed in 0.86s** |
| Suíte completa | `py -m pytest jarvis3/tests -v` | **356 passed in 25.73s** |
