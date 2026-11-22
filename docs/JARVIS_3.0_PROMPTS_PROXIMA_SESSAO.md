# Jarvis 3.0 — Prompts prontos (próxima sessão)

**Última fatia concluída:** **Dynamic Island MVP (Fatia 1)** — **FIELD OK** (Rodrigo *"muito bom"*, 2026-11-21) + **Island Hygiene Audit DONE** (`docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md`; **356 passed**; flaky `test_confirm_inline_*` resolvido). Coucou-parity (agent ticker, richer approve UX, etc.) = **deferred / sob demanda**.  
**Contexto:** MVP Coucou-inspired shipped em PyQt6 in-tree e auditado (10/10 hygiene PASS). P1.4 Calendar código **DONE**. Browser P1.2b–d + áudio TTS field PASS.  
**Modelo:** Gemini Neon (**swarm ok**). Opção B: `jarvis3/` + `docs/`. Sem commit unless asked.  
**Field smoke Drive+Calendar:** **BLOCKED / deferred** — pasta `%LOCALAPPDATA%\Jarvis3\secrets\` existe; `oauth_client.json` **ainda missing**. Sem fake credentials.  
**Próximo ativo (pipeline):** Google OAuth smoke **quando creds** · senão **P2 Colab real ONLY** depois (Coucou-parity continua **deferred / sob demanda**).  
**Resume OAuth (quando credencial):** dropar `oauth_client.json` →  
`py -c "from jarvis3.google.oauth import GoogleOAuthStore; GoogleOAuthStore().authorize_interactive(); print(GoogleOAuthStore().status())"`  
→ smoke voz Drive + Calendar → depois **P2 Colab ONLY** (casa/HA deferred).  
**Fila:** ① Dynamic Island MVP (**FIELD OK**) · ①b Island hygiene audit (**DONE**) · ② Google smoke (quando creds) · ③ P2 Colab · ④ chips/phone dashboard opcional · ⑤ P3.  
**Sob demanda (não filar):** Island Coucou-parity · Speakers barge-in · OS utils · Gmail · Docs/Sheets · Hermes/OpenBot real · review áudio Neon.  
**Estado:** P0 Golden Path 8/8 · P1.1–P1.4 + Island Fatia 1 **FIELD OK** + Hygiene Audit **DONE** (**356 passed**) · P1.2b–d + audio field PASS · smoke OAuth **BLOCKED** · Coucou-parity **deferred**.

Arquivo histórico abaixo (P0.5.x) mantido só como referência; **não** colar P0 agora.

---

## 0. Arranque rápido (cola primeiro se o chat for novo)

```text
Continuo o Jarvis 3.0. Lê docs/JARVIS_3.0_STATUS.md e docs/JARVIS_3.0_REVISAO_P0.md.
P0.1–P0.5a estão feitos (166 passed). Opção B, decisões fechadas.
Vamos por micro-fatias. Agora só a que eu indicar — não saltes para P1.
jarvis2.0/ congelado. Sem secrets.
```

---

## 1. P0.5.1 — `code_agent` real (primeira após o reset)

```text
Fatia P0.5a APROVADA (166 passed). Fase 3 — só P0.5.1 (não web_research nem agent_desktop).

Implementa code_agent REAL (ARQUITETURA + CONTRATO_EQUIPES + REVISAO §4 Bloco 1 + DECISOES #1):
1) Smoke test 1-shot google-antigravity SDK na conta AI Pro (ask read-only).
   Se auth/licença falhar: regista o resultado e sobe P0.5.1 com cursor como default
   atrás do mesmo contrato (antigravity fica primary no YAML quando passar).
2) backend_antigravity.py — LocalAgentConfig ask/plan; CapabilitiesConfig para edit;
   stream thoughts/tool_calls → job_progress; cancel asyncio.
3) backend_cursor.py — portar lógica de jarvis2.0/actions/cursor_agent.py (SÓ LER 2.0):
   subprocess cancelável (taskkill /T /F no cancel forçado), agent.ps1, ask rápido,
   sem \n\n a partir cmd.
4) CodeAgentAdapter + ProjectContextManager (sem active_fallback); ConfirmPolicy Nível 1 no edit.
5) pytest: ask/plan/edit com mocks, cancel sem órfão, failover antigravity→cursor,
   lock exclusivo 2 edits mesmo workspace.
Manter ≥166 verdes. Sem secrets. Sem Live real/app.py ainda.
```

---

## 2. P0.5.2 — `web_research` fundido

```text
Fatia P0.5.1 APROVADA. Fase 3 — só P0.5.2.

Porta e funde web_research + web_search de jarvis2.0 (SÓ LER) em jarvis3/adapters/web_research/
sob BaseAdapter + JobRuntime:
- modos: search, research, news, price, compare, fetch_page
- lock no cache; circuit breaker 429; bloqueio SSRF em fetch_page
- Outcome.ask para desambiguação; ContentReady sanitizado (UNTRUSTED) para HUD
- grounding Gemini quando couber
pytest offline com HTTP mockado. Manter suíte anterior verde.
jarvis2.0/ congelado. Sem agent_desktop. Sem secrets.
```

---

## 3. P0.5.3 — `agent_desktop` + paste pt-BR

```text
Fatia P0.5.2 APROVADA. Fase 3 — só P0.5.3.

1) WindowsPasteDriver (SendInput Ctrl+V) em ptbr/injector com restore_delay_s ~0.10s.
2) Porta agent_desktop de jarvis2.0 (SÓ LER) para jarvis3/adapters/agent_desktop/
   BaseAdapter, resource_lock=desktop_ui, set_value via PtBrTextInjector,
   lock _LAST, regex _COMBO, ConfirmPolicy só em ações destrutivas,
   bloqueio JARVIS + Cursor.exe.
pytest offline (CLI mockada) + acentos + clipboard ORIGINAL_CLIP preservado.
Manter suíte verde. Sem app.py/Live real ainda. Sem secrets.
```

---

## 4. P0.6 — Live real + `app.py` + telemetria + prompts

```text
Fatias P0.5.x APROVADAS. Fase 3 — só P0.6.

Fecha o caminho usável:
1) Transporte google-genai real em live_client.py (ladder de settings.yaml).
2) VoiceHost _mic_loop + audio_level no EventBus + SoundDeviceAudioIO.
3) jarvis3/app.py — bootstrap: config, EventBus.attach_loop, VoiceHost, JobRuntime,
   HUD, ledger, adapters registados; shutdown limpo (sem os._exit).
4) config/prompts/ (system_core, companion, foreman) enxutos em pt-BR.
5) telemetry/local_metrics.py (duração job, reconnects/h, barge_in_latency_ms).
pytest + smoke headless onde der. jarvis2.0/ congelado. Sem secrets no git.
NÃO declares Golden Path passado sem eu testar por voz.
```

---

## 5. Depois do P0.6 — tu testes o Golden Path

Não é prompt de implementação. Abre o Jarvis e corre as **8 frases** em `docs/JARVIS_3.0_ROADMAP.md` §4.  
Se algo falhar, cola no Antigravity:

```text
Golden Path falhou no cenário #N (descreve o que aconteceu).
Corrige só o necessário em jarvis3/. Mantém testes verdes. Sem expandir para P1.
```

---

## 6. Só quando Golden Path 8/8 passar — início P1 (referência)

```text
P0 Golden Path 8/8 APROVADO pelo Rodrigo. Inicia P1 em micro-fatias.
Primeira fatia P1.1: OAuth Google + Drive sync (só Drive, decisão #4:A) +
estrutura google/ sem secrets. Não Docker ainda. Não Hermes ainda.
```

---

## 7. Depois de P1.4 + Drive smoke (ponteiros futuros)

Ordem viva (2026-11-21, atualizada):

1. **Dynamic Island MVP (Fatia 1)** — **FIELD OK** (shipped; Coucou-parity **deferred / sob demanda**).  
1b. **Island hygiene audit** — **DONE** (`docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md`; **356 passed**; flaky `test_confirm_inline_*` resolvido).  
2. Drive+Calendar OAuth smoke quando `oauth_client.json` existir.  
3. **P2 Colab real ONLY** após smoke PASS (ou se Rodrigo puxar Colab) — casa/HA deferred; prompt TBD.  
4. Chips módulos / phone `dashboard/` — sob pedido.  
5. **P3** — ROADMAP §P3.

---

## Lembretes rápidos

- Uma fatia por mensagem; aprova antes da seguinte.  
- Se quota &lt; 25% no meio de uma fatia pesada → para.  
- Hermes/OpenBot / Speakers / OS / Gmail: **sob demanda** — não filar.  
- Status vivo: `docs/JARVIS_3.0_STATUS.md` — pede para atualizar ao fechar cada fatia.  
- **Modular:** contratos claros para absorver módulos ou migrar (STATUS §1.1).
