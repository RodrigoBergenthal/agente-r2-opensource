# Jarvis 3.0 — Prompt: Dynamic Island + Mascot (Coucou-inspired · fatia 1)

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Pré-requisito:** HUD 3.0 mínimo em `jarvis3/hud/` (P0.3+) + contratos `UiEvent`/`UiCommand` + `QtUiBridge` + `HudRuntimeWiring`.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Living docs:** `docs/JARVIS_3.0_STATUS.md` · `docs/JARVIS_3.0_ROADMAP.md` · `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md` · `docs/JARVIS_3.0_UI_E_UX.md`  
**Referência PRIMÁRIA:** [Coucou](https://github.com/Louis-CFM/coucou) — tiny friend no notch/topo; mascote soft (Mochi); vê atividade de agents; approve a partir da ilha; companion ambient — **não** dashboard cheio.  
**Referência secundária:** screenshot korus-like (cápsula + mascote + grelha) — **forma** só; NÃO clonar Stripe/GitHub/n8n/Vercel.  
**Decisão Rodrigo (2026-11-21):** Coucou style = direção certa; começar **agora** Neon (research → stack → MVP). P2 Colab + Google smoke **permanecem** na pipeline; **este** é o próximo paste.

---

## 0. Bloco pronto para colar

```text
MISSÃO (fatia Dynamic Island Coucou-inspired — research OBRIGATÓRIA + MVP): companion ambient no Windows — soft sticky mascot (squircle/eyes) + pill/island top-center; job/agent activity live; approve/confirm na ilha; hover/expand = logs/detalhes; voz primaria. Reimplementar em jarvis3/hud (PyQt6) reusando EventBus/bridge — NÃO vendor Coucou wholesale. Sem commit unless asked.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs/ STATUS / este prompt). jarvis2.0/ CONGELADO.
Zero secrets. Sem OAuth Google / Drive / Calendar / Colab nesta fatia.

PRIMARY REF (inspiração, não clone 1:1):
https://github.com/Louis-CFM/coucou
Coucou = tiny friend in notch / top of screen (macOS Swift; também builds Windows/Linux via Tauri). Watches AI coding agents, approve from notch, soft squircle mascot (Mochi) with eyes, ambient companion — NOT a full dashboard.

SECONDARY REF: korus-like capsule (pill escura + mascote + painel) — forma só; zero branding/chips de terceiros.

Jarvis mapping (Coucou → 3.0):
- Soft sticky mascot (squircle/eyes) = presença (estados voz LISTENING/SPEAKING/THINKING)
- Compact island/pill top = Windows sem notch → top-center always-on-top
- Agent activity live = JobRuntime (JobUpdated + cancel)
- Approve from island = ConfirmPolicy / ConfirmBanner (ResolveConfirm na ilha)
- Hover/expand = logs & details (LogAppended / LiveHealth)
- Minimal ambient UX — NÃO phone dashboard; NÃO grid Stripe/GitHub

═══════════════════════════════════════════════════════════════
0) RESEARCH PHASE OBRIGATÓRIA (ANTES DE CODIFICAR)
═══════════════════════════════════════════════════════════════
ANTES de qualquer implementação, na board:
A) Research Coucou (https://github.com/Louis-CFM/coucou):
   - Arquitetura: Swift/macOS notch vs Tauri Windows/Linux
   - Como mostra agent activity + approve UX
   - Licença (MIT?): o que se pode reusar como PADRÃO vs o que NÃO vendor
   - Conclusão: preferir REIMPLEMENTAR em PyQt6 no hud/ existente; só copiar padrões minúsculos se licença OK — nunca o repo inteiro
B) Outras Windows dynamic islands / always-on-top pills no GitHub
C) PyQt/Qt frameless translucent Tool-window patterns (DWM, hit-test, multi-monitor)
D) Resume 3–5 refs (URL + 1 linha) com pros/cons para Jarvis
E) Recomenda stack jarvis3: preferir PyQt6 já em jarvis3/hud/ a menos que research prove melhor alternativa que ainda caiba em Opção B (sem Electron/Tauri runtime paralelo, sem avatar 3D)
F) Só DEPOIS do research report → implementa MVP abaixo

NÃO saltes research. NÃO vendor Coucou wholesale. NÃO clones korus branding/chips.

═══════════════════════════════════════════════════════════════
1) INTENT DE PRODUTO
═══════════════════════════════════════════════════════════════
- Ambient companion (estilo Coucou): presença pequena contínua, não painel cheio.
- Mascote soft sticky (squircle + eyes leves SVG/QPainter) = estado voz.
- Pill top-center always-on-top (Windows sem notch).
- Activity live: jobs ativos JobRuntime; Cancelar via UiCommand existente.
- Approve/confirm NA ILHA: ConfirmRequested → UI approve/deny na expand (mesmo ConfirmPolicy/ConfirmBanner fail-closed; não bypassar).
- Hover ou expand curto: tail de logs/status (LogAppended / LiveHealth).
- Voz continua primaria; HUD full atual = fallback (toggle/hotkey).
- Chips módulos (Drive/Calendar/Browser/code/Hermes) FORA fatia 1 (default NÃO).

═══════════════════════════════════════════════════════════════
2) REUSAR (não reinventar contratos)
═══════════════════════════════════════════════════════════════
- jarvis3/hud/events.py — UiEvent / UiCommand (VoiceStateChanged, JobUpdated, LiveHealthUpdated, LogAppended, ConfirmRequested, ResolveConfirm, CancelJob, …)
- jarvis3/hud/bridge.py — QtUiBridge (QueuedConnection) + HudRuntimeWiring + NullUiBridge
- EventBus + JobRuntime + ConfirmPolicy
- theme.py (estender QSS; sem HueWheel 2.0)
Rebuild chrome only: IslandShell + MascotWidget + expand/hover panels. HudMainWindow full = fallback, não apagar.

═══════════════════════════════════════════════════════════════
3) MVP FATIA 1 — DELIVERABLES (após research report)
═══════════════════════════════════════════════════════════════
1) Frameless always-on-top translucent (ou equivalente) pill top-center (monitor primario; documenta multi-monitor se parcial).
2) Soft mascot squircle/eyes (SVG/QLabel/QPainter) ligado a VoiceStateChanged — ZERO avatar 3D/mesh/viseme.
3) Live job strip: jobs ativos + Cancelar; 1 linha Live health.
4) Confirm/approve na ilha: quando ConfirmRequested, expand mostra summary + Autorizar/Negar → ResolveConfirm (mesma política fail-closed/timeout).
5) Hover (ou expand leve): recent log/status tail coalescido; budget Qt CPU idle <1% / ativo ≤~3%.
6) Toggle/hotkey → HUD completo atual.
7) pytest QT_QPA_PLATFORM=offscreen: smoke island create/state/expand/hover/confirm path sem crash; suite ≥ atual (hoje 345).
8) Atualiza docs/JARVIS_3.0_STATUS.md + pointer PROMPTS_PROXIMA_SESSAO.

═══════════════════════════════════════════════════════════════
4) NÃO FAZ / NÃO REGREDIR
═══════════════════════════════════════════════════════════════
- Vendor Coucou / Tauri stack / Swift code wholesale (inspiração + tiny patterns só se MIT OK)
- Clonar korus branding; chips Stripe/GitHub/n8n/Vercel; swipe identities
- dashboard/ phone; avatar 3D; typewriter; HueWheel; SYS MONITOR 2.0
- Quebrar ConfirmPolicy / fail-closed
- PyQt6 fora de jarvis3/hud/; tocar jarvis2.0/ (exceto leitura)
- OAuth Google / Drive / Calendar / Gmail / Colab nesta fatia
- Electron/Tauri paralelo sem prova forte na research que caiba Opção B
- Secrets; commit unless asked

═══════════════════════════════════════════════════════════════
5) ACEITE
═══════════════════════════════════════════════════════════════
- [ ] Research report: Coucou (Swift vs Tauri) + 3–5 refs + pros/cons + stack recomendada (PyQt6 preferido)
- [ ] Pill top-center always-on-top translucente + soft mascot estados voz
- [ ] Jobs live + cancel na ilha; Live health line
- [ ] Confirm/approve na ilha via ConfirmPolicy (fail-closed)
- [ ] Hover/expand = log/status tail; HUD full fallback
- [ ] pytest offscreen verde; ≥ suíte anterior; zero secrets
- [ ] STATUS atualizado; sem commit unless asked

═══════════════════════════════════════════════════════════════
6) SEM COMMIT unless asked
═══════════════════════════════════════════════════════════════
```

---

## 1. Como o Rodrigo usa

1. Gemini Neon (swarm ok) · cola a **§0**.  
2. Anexa / aponta: `https://github.com/Louis-CFM/coucou` · `jarvis3/hud/` · `docs/JARVIS_3.0_UI_E_UX.md` · este prompt.  
3. Exige na board: **research Coucou + refs primeiro**, depois código MVP.  
4. Após merge local: smoke visual (pill + mascot + jobs + confirm na ilha + hotkey HUD) + suite offscreen.  
5. **Paralelo (não bloqueia):** Google smoke quando `oauth_client.json` existir; P2 Colab após smoke PASS.

---

## 2. Research checklist (Neon preenche na board)

| # | Item | Nota |
| --- | --- | --- |
| R1 | Coucou repo: Swift notch vs Tauri Win/Linux | arquitetura + UX approve |
| R2 | Licença Coucou — vendor vs reimplement | preferir reimplement PyQt6 |
| R3 | 2–4 outras Windows dynamic-island / AOT pills | URL + 1 linha |
| R4 | PyQt6 frameless / translucent / Tool / DWM | hit-test, multi-monitor |
| R5 | Pros/cons tabela (3–5 refs) → stack final | default **PyQt6 in-tree** |
| R6 | Riscos: focus steal vs barge-in; agent_desktop self-exclude; click-through | mitigações |

---

## 3. Brief prévio (Cursor) + ajuste Coucou — fora do §0

**HUD hoje:** `QMainWindow` clássica — não frameless/AOT/translucente. Contratos `UiEvent`/`UiCommand` → `QtUiBridge` → `HudRuntimeWiring` já prontos.

**Coucou fit (Rodrigo):** ambient companion &gt; dashboard. Soft mascot + notch/pill + agent watch + approve-from-island = mapeamento direto para voz + JobRuntime + ConfirmPolicy.

**Korus (secundário):** cápsula/mascote como forma; grelha de integrações **fora** do MVP.

**MVP in / out:**

| In (fatia 1) | Out |
| --- | --- |
| Soft squircle mascot + pill AOT | Vendor Coucou/Tauri; korus chips |
| Jobs live + cancel | Phone `dashboard/` |
| Confirm/approve na ilha | Avatar 3D |
| Hover log tail + HUD fallback | OAuth / Colab nesta fatia |

---

## 4. Fatias seguintes

| Ordem | Fatia | Nota |
| --- | --- | --- |
| **Agora (Neon)** | **Island Coucou-inspired fatia 1** | research → PyQt6 shell + mascot + jobs + confirm |
| Paralelo campo | Drive+Calendar OAuth smoke | quando credencial |
| Pipeline | P2 Colab real ONLY | após smoke PASS |
| Depois | Chips módulos opcionais / phone dashboard | sob pedido |
| Depois | P3 | ROADMAP |

---

*Prompt Neon — Dynamic Island Coucou-inspired fatia 1 — 2026-11-21.*
