# Jarvis 3.0 — Prompt P1.4: Workspace opt-in (Calendar-first)

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Pré-requisito:** P1.1/P1.1b OAuth + Drive `drive.file` em código; `include_granted_scopes=true` já no fluxo.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Living docs:** `docs/JARVIS_3.0_STATUS.md` · `docs/JARVIS_3.0_ROADMAP.md` · `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md` · `docs/JARVIS_3.0_DECISOES_ABERTAS.md` (#4 incremental, #6 Calendar) · `docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md` §2.2

---

## 0. Bloco pronto para colar

```text
MISSÃO (fatia P1.4 — Workspace opt-in, Calendar-first): alargar o OAuth Google de forma INCREMENTAL para Google Calendar (só esta fatia). Listar eventos por voz + criar evento só após ConfirmPolicy (voz). Sem Gmail. Sem Docs API nova. Sem commit a menos que eu peça.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs/ STATUS / este prompt). jarvis2.0/ CONGELADO.
Zero secrets no git / Drive / ledger. Secrets só em %LOCALAPPDATA%\Jarvis3\secrets\ (oauth_client.json + token.json já definidos no P1.1).

CONTEXTO (não reinventar):
- Decisão #4:A: P1.1 começou só com drive.file; Workspace entra incremental depois.
- Decisão #6: lembretes/agenda → Google Calendar (não portar schtasks).
- OAuth único já existe: jarvis3/google/oauth.py (InstalledAppFlow + include_granted_scopes="true").
- google.yaml hoje: scopes=[drive.file]; drive.enabled; pasta Jarvis 3.0/{memory,research,plans,artifacts}.
- ConfirmPolicy Nível 1 (voz, "Sim, pode"/"Pode") já usada em code_agent edit — reutilizar o mesmo padrão em create_event.
- Spec: GOOGLE_E_CONTAINERS §2.2 Nível 2 → Calendar calendar.events (read+write de eventos); ROADMAP P1 aceite voz: "o que eu tenho na agenda amanhã?" + "cria um evento sexta às 15h" (com confirm).

UMA FATIA SÓ — Calendar (não Gmail, não Docs/Sheets API extra; Docs gerados pelo Jarvis continuam sob drive.file).

FAZ:
1) config/google.yaml: bloco calendar (enabled: true) + escopo incremental
   https://www.googleapis.com/auth/calendar.events
   Mantém drive.file. NÃO substituir scopes — UNION incremental (drive.file + calendar.events quando calendar.enabled).
   Helper em google/config.py: scopes_for_enabled_connectors() (ou equivalente) usado pelo OAuthStore.
2) google/oauth.py: ao pedir novos scopes, reautorizar com include_granted_scopes (já preparado); status() deve reportar scopes efetivos; boot sem token/client continua degraded (não crash).
3) google/calendar.py (novo, lazy imports googleapis): list_events(time_min, time_max, calendar_id="primary", max_results) + create_event(summary, start, end, …). HTTP/API mockável nos testes. Timezone: America/Sao_Paulo (ou settings existentes) — documenta no outcome.
4) adapters/calendar_sync.py (ou calendar_adapter) sob BaseAdapter + JobRuntime:
   commands: status | list_events | create_event
   - list_events: read-only, sem ConfirmPolicy
   - create_event: ConfirmPolicy Nível 1 (voz) obrigatório antes de gravar; fail-closed se sem confirm
   - cancelável via JobRuntime; outcome + wrap_untrusted no conteúdo de eventos de terceiros se aplicável
   - healthcheck degraded se OAuth em falta (paridade drive_sync)
5) Wiring mínimo: teams.yaml, prompts (system_core / mode_foreman / loader tool declaration), router aliases (calendar / agenda / google_calendar → team), app.py register.
   Exemplos de intent: "o que eu tenho na agenda amanhã?" → list_events; "cria um evento sexta às 15h …" → pedir confirm → create_event.
6) pytest offline com Calendar API mockada: list OK; create bloqueado sem confirm; create OK com confirmed; OAuth scopes union; suite anterior verde (manter contagem ≥ atual).
7) Atualiza docs/JARVIS_3.0_STATUS.md (P1.4 Calendar-first) + pointer em PROMPTS_PROXIMA_SESSAO se necessário.

NÃO FAZ / NÃO REGREDIR:
- Gmail (readonly/compose) — fatia seguinte
- Docs/Sheets API além de drive.file
- Docker / browser_control P1.2* (fail-fast, cancel_all, Bing extract, DDG CAPTCHA narration)
- Hermes/OpenBot real (mock HTTP P1.3 intacto)
- Voice barge-in / EchoGuard defaults / SoundDeviceAudioIO writer (TTS playback)
- Drive sanitize / pasta Jarvis 3.0 / drive_sync save_text|ensure_folders|status
- Secrets no repo; commit (unless asked)

ACEITE:
- [ ] google.yaml + OAuth: drive.file preservado; calendar.events só se calendar.enabled; include_granted_scopes na reauth
- [ ] Tool calendar: list_events devolve resumo narrável (hora + título) sem confirm
- [ ] create_event exige ConfirmPolicy voz; sem "Sim, pode" / equivalente → não grava
- [ ] Boot sem oauth_client.json / token → health degraded, app sobe
- [ ] pytest offline verde; zero secrets no git
- [ ] STATUS atualizado; sem commit unless asked
- [ ] Smoke voz (quando Rodrigo tiver oauth_client.json + reauth Calendar): "agenda amanhã?" + "cria evento …" com confirm
```

---

## 1. Como o Rodrigo usa

1. Gemini Neon (swarm ok) · cola a **§0**.  
2. Anexa / aponta: `jarvis3/config/google.yaml`, `jarvis3/google/{oauth,config,drive,__init__}.py`, `jarvis3/adapters/drive_sync.py`, `jarvis3/orchestrator/confirm_policy.py`, prompts + `app.py` / `teams.yaml`.  
3. Spec viva: `docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md` §2.2 · DECISOES #4/#6 · ROADMAP P1 Workspace.  
4. Após merge local: colocar/manter `oauth_client.json` em `%LOCALAPPDATA%\Jarvis3\secrets\`, reautorizar (scopes incrementais), smoke por voz.  
5. **Paralelo opcional:** smoke Drive P1.1 ("salva o resumo no Drive") quando o client JSON existir — não bloqueia esta fatia de código.

---

## 2. Fatias seguintes (fora deste paste)

| Ordem | Fatia | Nota |
| --- | --- | --- |
| **Agora** | **P1.4 Calendar** (este prompt) | list + create c/ ConfirmPolicy |
| Seguinte | Gmail opt-in | `gmail.readonly` (+ compose depois, confirm no send) |
| Depois | Docs/Sheets se necessário | preferir `drive.file` para artefatos Jarvis |
| Paralelo campo | Drive OAuth smoke | quando `oauth_client.json` estiver no sítio |
| Depois P1 | Barge-in Speakers · utilitários OS | ROADMAP |

---

*Implementação Neon — P1.4 Workspace Calendar-first — 2026-11-21.*
