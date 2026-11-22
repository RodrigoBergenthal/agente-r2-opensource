# Jarvis 3.0 — Prompt: Dynamic Island hygiene audit (pós-MVP)

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Pré-requisito:** Dynamic Island MVP Fatia 1 **FIELD OK** (Rodrigo *"muito bom"*, 2026-11-21; **355 passed**).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Living docs:** `docs/JARVIS_3.0_STATUS.md` · `docs/JARVIS_3.0_ROADMAP.md` · `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md` · `docs/JARVIS_3.0_ISLAND_RESEARCH.md` · `docs/JARVIS_3.0_HIGIENE.md` · `docs/JARVIS_3.0_UI_E_UX.md`  
**Intent:** análise de código **full-ish** + higiene + fix do teste flaky — **NÃO** expansão Coucou-parity (ticker/approve UX).  
**Decisão Rodrigo:** próximo Neon paste = este audit; Coucou-parity continua **deferred / sob demanda**.

---

## 0. Bloco pronto para colar

```text
MISSÃO (Island hygiene audit — ANALYZE first, then minimal fix): após Dynamic Island MVP Fatia 1 FIELD OK, fazer auditoria de código + higiene do HUD island. NÃO expandir Coucou-parity. Fix OBRIGATÓRIO do teste flaky test_confirm_inline_*. Patches mínimos só para issues reais. Sem commit unless asked.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs/ STATUS / este prompt / relatório). jarvis2.0/ CONGELADO — zero edits.
Zero secrets. Sem Google OAuth / Drive / Calendar / Colab / Coucou feature fatia nesta sessão.
Baseline: 355 passed · QT_QPA_PLATFORM=offscreen · FIELD OK visual (Rodrigo "muito bom").

Contexto: MVP Coucou-inspired já shipped em PyQt6 in-tree (MascotWidget + DynamicIslandWindow + --hud-mode). Esta fatia = higiene + estabilidade de testes, NÃO redesign nem parity extras.

═══════════════════════════════════════════════════════════════
0) ANALYZE FIRST — BOARD REPORT (ANTES DE QUALQUER PATCH)
═══════════════════════════════════════════════════════════════
Lê e reporta na board (achados factuais, riscos, smells — sem redesign):

A) jarvis3/hud/island_window.py
   - flags (Tool / Frameless / AOT / translucent / WA_ShowWithoutActivating / WA_TranslucentBackground)
   - timers (só confirm countdown 1Hz OK; proibir timers contínuos 60fps / idle poll)
   - confirm inline + lock + timeout fail-closed
   - jobs live / CancelJob / Live health / hover-expand / LogAppended tail
B) jarvis3/hud/widgets/mascot_widget.py
   - 100% event-driven? VoiceStateChanged / AudioLevelSample
   - sem QTimer contínuo; sem paint storm
C) jarvis3/hud/theme.py — ISLAND_STYLESHEET (QSS island)
D) jarvis3/hud/main_window.py — create_hud_shell / launch_hud / toggle island↔full
E) jarvis3/app.py — --hud-mode {island,full} wiring
F) jarvis3/hud/bridge.py + jarvis3/hud/events.py — QueuedConnection, UiEvent/UiCommand usage from island
G) jarvis3/tests/test_hud_island.py — cobertura + flaky test_confirm_inline_* (fails in full file, passes alone)

Formato board: ficheiro → 2–5 bullets (OK / smell / bug). Sem código ainda.

═══════════════════════════════════════════════════════════════
1) HYGIENE CHECKLIST (validar + corrigir só se falhar)
═══════════════════════════════════════════════════════════════
- [ ] PyQt6 ONLY under jarvis3/hud/ (grep imports; zero PyQt fora de hud/)
- [ ] Zero QApplication.processEvents (e equivalentes busy-wait)
- [ ] Zero QTimer contínuo excepto confirm countdown (1Hz / single-shot OK)
- [ ] ConfirmPolicy fail-closed intacto (timeout → deny/lock; sem bypass)
- [ ] WA flags / always-on-top / Tool window = OK e documentados se edge-case
- [ ] CPU budget: idle ~<1%; activo ≤~3% (sem 60fps paint/timer)
- [ ] Thread-safety: bridge via QueuedConnection; UI só na thread Qt
- [ ] Opção B: só jarvis3/ + docs; jarvis2.0/ untouched
- [ ] Zero secrets no repo / diffs
- [ ] jarvis2.0/ intacto (zero edits)

═══════════════════════════════════════════════════════════════
2) FIX OBRIGATÓRIO — test_confirm_inline flaky
═══════════════════════════════════════════════════════════════
KNOWN: test_confirm_inline_lock_approve_deny_resolved_and_fail_closed_timeout
  - FALHA quando corre o ficheiro / suíte completa
  - PASSA isolado
Causa típica: timing/offscreen + QTimer countdown + partilha de estado/qapp entre testes.
REQUERIDO:
- Tornar determinístico sob QT_QPA_PLATFORM=offscreen
- Preferir: fake/injected clock, QTest/qWait controlado, singleShot com intervalo injectável,
  isolation de fixtures, ou countdown sem depender de wall-clock flaky
- NÃO skip; NÃO xfail permanente; NÃO processEvents em produção
- Após fix: teste passa SOZINHO e NO ficheiro completo e NA suíte

═══════════════════════════════════════════════════════════════
3) PATCHES MÍNIMOS (só issues reais do audit)
═══════════════════════════════════════════════════════════════
- Só corrigir bugs/higiene confirmados no board report
- Sem redesign visual; sem Coucou ticker; sem richer approve UX
- Sem avatar 3D / mesh / viseme; sem Tauri/Electron; sem dashboard phone
- Sem tocar browser_control, Calendar, voice playback writer (excepto se audit provar acoplamento — improvável; então NÃO mexer)
- Sem OAuth / Colab / Google

═══════════════════════════════════════════════════════════════
4) TESTES + RELATÓRIO + STATUS
═══════════════════════════════════════════════════════════════
1) Re-run: QT_QPA_PLATFORM=offscreen py -m pytest jarvis3/tests -v
   → DEVE ficar verde; documenta contagem exacta (ex. N passed)
2) Escreve docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md (curto):
   - findings do board
   - hygiene checklist PASS/FAIL
   - fix do flaky (antes/depois)
   - patches mínimos aplicados
   - contagem pytest final
3) Actualiza docs/JARVIS_3.0_STATUS.md:
   - próxima fatia Neon = este audit DONE (ou WIP se bloqueado)
   - Coucou-parity continua deferred / sob demanda
   - nota flaky resolvida (ou residual se ainda houver — só se evidência)
4) Pointer docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md se necessário

═══════════════════════════════════════════════════════════════
5) NÃO FAZ / NÃO REGREDIR
═══════════════════════════════════════════════════════════════
- Coucou-parity (agent ticker, richer approve UX, etc.)
- Redesign island / mascot / QSS cosmético
- Avatar 3D; Tauri; Electron; phone dashboard; HueWheel; SYS MONITOR 2.0
- Google OAuth / Drive / Calendar / Colab / Gmail
- Editar jarvis2.0/
- Secrets; commit unless asked
- Quebrar: browser_control (P1.2b–d), Calendar opt-in (P1.4), voice playback writer TTS, ConfirmPolicy fail-closed

═══════════════════════════════════════════════════════════════
6) ACEITE
═══════════════════════════════════════════════════════════════
- [ ] Board report de análise nos 7 alvos (island_window, mascot, theme QSS, create_hud_shell/launch_hud, app --hud-mode, bridge/events, test_hud_island)
- [ ] Hygiene checklist verde (ou falhas corrigidas com patch mínimo)
- [ ] test_confirm_inline_* determinístico offscreen (suite + ficheiro + isolado)
- [ ] pytest QT_QPA_PLATFORM=offscreen verde; contagem documentada (≥355 ou N exacto)
- [ ] docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md escrito
- [ ] STATUS actualizado; Coucou-parity ainda deferred
- [ ] Sem regressão: browser · calendar · voice playback writer · ConfirmPolicy
- [ ] Sem commit unless asked; zero secrets; jarvis2.0 untouched

═══════════════════════════════════════════════════════════════
7) SEM COMMIT unless asked
═══════════════════════════════════════════════════════════════
```

---

## 1. Como o Rodrigo usa

1. Gemini Neon (swarm ok) · cola **só** o bloco `text` da **§0**.  
2. Anexa / aponta: `jarvis3/hud/` · `jarvis3/tests/test_hud_island.py` · `docs/JARVIS_3.0_STATUS.md` · este prompt.  
3. Exige na board: **ANALYZE first** → hygiene checklist → fix flaky → patches mínimos → pytest → report.  
4. Recusa Coucou-parity / redesign se Neon tentar expandir.

---

## 2. Do-not-regress (lembrar no review)

| Área | Expectativa |
| --- | --- |
| Browser P1.2b–d | Intact; sem tocar `containers/browser` / adapter |
| Calendar P1.4 | Intact; opt-in + ConfirmPolicy `create_event` |
| Voice TTS writer | Intact (`audio_io` playback blocking writer) |
| ConfirmPolicy | Fail-closed; island confirm usa mesmo contrato |

---

## 3. Entregáveis esperados do Neon

1. Board analysis (7 alvos).  
2. Hygiene checklist.  
3. Fix flaky `test_confirm_inline_*`.  
4. Minimal patches (se preciso).  
5. `docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md`.  
6. STATUS + pytest count.
