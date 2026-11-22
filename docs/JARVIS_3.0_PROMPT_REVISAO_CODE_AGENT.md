# Jarvis 3.0 — Prompt de revisão: `code_agent` travado / lento

**Quando usar:** ask simples (“arquivo principal”) fica `RUNNING` minutos só com `[antigravity] Iniciando 'ask'…`, HUD sem progresso real, Live OFFLINE.  
**Modelo:** Gemini / Antigravity (Medium ou Orchestrator + workers). Swarm **só nesta fatia**.  
**Contexto a anexar (se chat novo):** este ficheiro + `docs/JARVIS_3.0_STATUS.md` + `docs/JARVIS_3.0_ROADMAP.md` §4 (Golden Path #1/#2/#7).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Estado baseline:** P0.1–P0.6 em código · **236 passed** · `jarvis2.0/` congelado · Opção B (`jarvis3/`).

---

## 0. Bloco pronto para colar (Gemini / Antigravity)

```text
MISSÃO (fatia ÚNICA): diagnosticar + corrigir o path code_agent do Jarvis 3.0 que trava / fica inaceitavelmente lento no ask.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/. jarvis2.0/ congelado. Sem secrets. Sem commit a menos que eu peça.

EVIDÊNCIA DE CAMPO (HUD, 2026-11-21 ~19:11–19:14):
- Pedido: descobrir o arquivo principal do projeto Jarvis 3.0.
- Job #job_20261121_221115_0e8f75 · code_agent:antigravity · RUNNING 201s+.
- Única mensagem: "[antigravity] Iniciando 'ask' (read_only=True)." — zero tool_call, zero stream, ContentPanel vazio.
- Utilizador pergunta "Achou?" → narrator/status só diz "ainda rodando".
- Badge projeto OK (Jarvis 3.0, lock livre). Live = OFFLINE (recon:0 | ledger:ok).

SLA: ask simples ("qual o arquivo principal?") deve responder em <30–60s (alvo: apontar jarvis3/app.py ou entry real). Hoje o hard timeout de ask é 360s (teams.yaml) — inaceitável para ficar preso no start sem progresso.

ESCOPO (lê e repara o necessário):
- jarvis3/adapters/code_agent/backend_antigravity.py
- jarvis3/adapters/code_agent/backend_cursor.py
- jarvis3/adapters/code_agent/adapter.py
- jarvis3/jobs/runtime.py (+ contracts se preciso)
- jarvis3/orchestrator/confirm_policy.py
- jarvis3/orchestrator/router.py
- jarvis3/orchestrator/narrator.py
- jarvis3/voice/host.py
- jarvis3/config/teams.yaml
- jarvis3/config/prompts/* (se afetar ask)
- HUD job progress (jarvis3/hud/bridge.py + JobsPanel)

NÃO REGREDIR (bugs já corrigidos):
1) LIST_DIR off by default no SDK → enabled_tools é allowlist TOTAL; SEM "FINISH" → AntigravityExecutionError / loop eterno. Manter FINISH + tools de discovery em _READ_ONLY_TOOL_NAMES.
2) Side-streams hang: drain single-cursor em .chunks (não cancelar siblings mid-__anext__). Tokens devem completar; timeout do JobRuntime → TIMED_OUT (JOB_TIMEOUT), NÃO CANCELLED falso.
3) Voz "Pode" / confirm_reply → ConfirmPolicy resume → job_started real → announce done (Golden Path #7).
4) Snapshot/selection/clipboard: FORA DE ESCOPO salvo se bloquear o hang.

HIPÓTESES A INVESTIGAR (agora o hang é no START, não só em exception):
- Stream nunca emite após emit ask_start (chat/ask pendurado antes do 1º chunk).
- Espera implícita por FINISH / tool loop silencioso sem job_progress.
- Failover antigravity→cursor só dispara em FAILED/TIMED_OUT com códigos (ANTIGRAVITY_ERROR, JOB_TIMEOUT, execution_error…) — NÃO há failover por STALL enquanto o primary ainda está "rodando".
- Progress events não chegam ao HUD (só a mensagem inicial).
- Live OFFLINE vs job local: status_query/"Achou?" não deve mentir com esperança eterna; deve refletir fase real ou stall.

OUTCOMES OBRIGATÓRIOS:
A) Soft timeout / progress watchdog: se N segundos sem tool_call/chunk/progress útil após ask_start → failover para cursor OU falha com reason clara (ex. ANTIGRAVITY_STALL) + job_progress visível. N sugerido ~20–45s (configurável em teams.yaml); NÃO esperar os 360s cegos.
B) HUD mostra progresso real (nomes de tools / fases), nunca "Iniciando" para sempre.
C) Ask "arquivo principal" responde rápido com jarvis3/app.py (ou entry real).
D) Edit confirm path intacto: Pode → job_started → announce done.
E) pytest novos: hang detection / failover on stall (mock sem chunks); manter suíte verde (baseline 236+).
F) Não partir defaults de echo/barge-in (notebook_headset, voice_enabled, etc.).

ACEITE (checklist):
- Golden Path #1: ask enfileira <200ms, conversa livre não bloqueia, JobsPanel com progresso real.
- Golden Path #2: "Como vai?"/"Achou?"/"Terminou?" usam progresso/resultado real; 1 nudge ao done.
- Golden Path #7: projeto Jarvis 3.0 → ask arquivo principal rápido → edit só após "Pode"/confirm.

Trabalha em micro-passos: (1) root-cause no código com paths/linhas, (2) patch mínimo, (3) testes, (4) como validar no HUD. Não declares Golden Path 8/8 — só eu valido por voz.
```

---

## 1. Prompt expandido (contexto técnico para o swarm)

Usa o bloco da §0 como instrução principal. Abaixo está o mapa factual do código **no momento desta evidência** — cita estes valores; não inventes timeouts.

### 1.1 Timeouts e failover atuais (factuais)

| Camada | Valor atual | Ficheiro |
| --- | --- | --- |
| `JobSpec.timeout_s` default | `600.0` | `jarvis3/jobs/contracts.py` |
| Override por modo (`code_repo`) | ask **360s**, plan **480s**, edit **600s** | `jarvis3/config/teams.yaml` → `teams.code_repo.modes.*.timeout_s` |
| Aplicação do override | se `spec.timeout_s == 600.0` e mode/team tem `timeout_s` | `jarvis3/jobs/runtime.py` |
| Cursor CLI defaults (se spec não traz) | ask **90s**, plan **120s**, edit **300s** | `jarvis3/adapters/code_agent/backend_cursor.py` `_DEFAULT_TIMEOUTS` |
| Failover YAML | `backend_unavailable`, `auth_error`, `sdk_not_installed`, `execution_error` | `teams.yaml` `auto_fallback_on` |
| Failover runtime (adapter) | só se primary terminou `FAILED`/`TIMED_OUT` + códigos (`ANTIGRAVITY_ERROR`, `JOB_TIMEOUT`, …) ou `execution_error` / `ExecutionError` no meta | `adapter.py` `_should_runtime_failover` |
| Progress watchdog de job | **inexistente** hoje | — |
| Live `StallWatchdog` | default **35s** (voz/Live, separado do code_agent) | `jarvis3/app.py` / `voice/watchdog.py` |

**Conclusão para o revisor:** um ask pode ficar 201s+ (e até ~360s) no primary **sem** failover, desde que a task asyncio ainda esteja viva e sem exceção — exactamente o sintoma do HUD.

### 1.2 Mensagem de start (a que o HUD mostrou)

Em `backend_antigravity.py` `execute()`:

- Emite imediatamente `job_progress` com `phase="{mode}_start"` e  
  `message="[antigravity] Iniciando '{mode}' (read_only={read_only})."`
- Só depois cria o agent, chama `chat`/`ask`, e drena `.chunks` (single-cursor) emitindo `*_thought` / `*_tool_call` / `*_stream`.

Se o HUD ficou **só** nessa mensagem por 201s, o hang está **entre** o emit de start e o primeiro chunk classificado (ou o drain nunca avança / nunca emite).

### 1.3 Allowlist read-only (não regressir)

`_READ_ONLY_TOOL_NAMES` em `backend_antigravity.py` deve continuar a incluir discovery **e** `"FINISH"`:

`VIEW_FILE`, `LIST_DIR`, `FIND_FILE`, `SEARCH_DIR`, `SEARCH_WEB`, `READ_URL_CONTENT`, `FINISH`

Comentário no código: `enabled_tools` é allowlist total; omitir `FINISH` impede o fim do turno → `AntigravityExecutionError`.

### 1.4 Side-streams / timeout labelling (não regressir)

- Drain unificado via `.chunks` (evita CancelledError por cursores irmãos).
- Teste: `test_antigravity_completes_when_side_streams_hang`.
- `JobRuntime`: timeout → `JobState.TIMED_OUT` + `JOB_TIMEOUT` (não `CANCELLED`). Teste Golden Path #7: `test_antigravity_timeout_via_runtime_is_timed_out_not_cancelled`.

### 1.5 Confirm / voz “Pode” (não regressir)

- `ConfirmPolicy` + `VoiceHost` (`confirm_reply`, `note_user_utterance`) + router.
- Edit risk_level 1: aguarda confirmação; “Pode” / frases naturais → resume → `job_started` → narrator announce.
- Testes em `test_p05a_orchestrator_fixes.py` (Golden Path #7).

### 1.6 Live OFFLINE vs job local

Live OFFLINE (badge vermelho) **não** deve impedir o job local de progredir, mas:

- status/"Achou?" não pode ser só “ainda processando, já deve acabar” sem dados;
- se houver stall detectado, narrator/status deve expor fase (`ask_start` sem tools há Ns) ou failover em curso.

Investigar se OFFLINE/reconnect interfere com flush do narrator ou com a percepção de progresso (secundário ao hang do backend).

---

## 2. Desenho esperado da correção (orientação, não ditado cego)

O revisor escolhe o desenho mínimo que passe o aceite. Preferências do dono:

1. **Progress watchdog** no `AntigravityCodeBackend` e/ou `CodeAgentAdapter` / wrapper no `JobRuntime`:
   - timestamp do último `job_progress` útil (tool_call / stream / thought);
   - após `stall_s` sem progresso → cancelar cooperativamente o primary e **failover cursor** (ask/plan) ou falhar com `error_code` claro + `recoverable=True` onde fizer sentido;
   - emitir `job_progress` com `phase=ask_stall` / `ask_failover` **antes** de trocar.
2. Config em `teams.yaml` sob `backends.antigravity`, ex.: `progress_stall_s: 30` (ou nome equivalente).
3. HUD: `JobsPanel` já consome `job_progress` — garantir mensagens com **nome da tool** (`phase=ask_tool_call`), não só start.
4. Prompt de ask (se necessário): reforçar resposta curta com path exacto para “arquivo principal / entrypoint” — sem partir prompts companion/foreman.
5. Testes offline com fake agent que **nunca** emite chunks → assert failover ou `TIMED_OUT`/`STALL` em ≪ 360s.

---

## 3. Checklist de aceite (Golden Path #1 / #2 / #7)

Copia e marca após o patch:

### Golden Path #1 — Job + conversa livre
- [ ] `job_started` em < 200 ms; voz/companion não ficam mudos mid-tool.
- [ ] JobsPanel: cronómetro + **mensagens de progresso além de “Iniciando”** (tools ou failover explícito).
- [ ] Ask de análise não bloqueia a UI nem a conversa livre.

### Golden Path #2 — “Como vai?” / “Achou?” / “Terminou?”
- [ ] Durante o job: resposta com etapa/tempo **reais** (não “já deve acabar” eterno).
- [ ] Ao concluir: **um** nudge/síntese; “Terminou?” não reexecuta o ask.
- [ ] ContentPanel recebe artefacto/resumo quando houver.

### Golden Path #7 — Projeto + ask + edit confirm
- [ ] Badge **Jarvis 3.0** activo.
- [ ] Ask “arquivo principal” → resposta rápida citando **`jarvis3/app.py`** (ou entry real confirmado).
- [ ] Edit só após confirmação por voz (“Pode” / “Sim, pode”) → `job_started` → done anunciado.
- [ ] Failover/stall no ask **não** parte o caminho de confirm do edit.

### Regressões / higiene
- [ ] `py -m pytest jarvis3/tests -v` verde (baseline **236+**, com testes novos de stall).
- [ ] Defaults echo/barge-in intactos.
- [ ] Zero secrets; só `jarvis3/`; sem commit salvo pedido explícito.
- [ ] Não declarar Golden Path 8/8 — validação por voz é do Rodrigo.

---

## 4. Como o Rodrigo cola isto no Gemini

1. Abre um chat novo no Gemini / Antigravity com o workspace **Jarvis 3.0**.
2. Anexa (ou `@`) este ficheiro: `docs/JARVIS_3.0_PROMPT_REVISAO_CODE_AGENT.md`.
3. Copia **só** o bloco `text` da **§0** e cola como primeira mensagem (podes acrescentar o screenshot do HUD).
4. Deixa o swarm diagnosticar → patch → pytest; tu validas #1/#2/#7 por voz no HUD.

---

## 5. Referências rápidas

| Doc | Uso |
| --- | --- |
| `docs/JARVIS_3.0_STATUS.md` | baseline 236 testes, P0.6 |
| `docs/JARVIS_3.0_ROADMAP.md` §4 | frases Golden Path |
| `docs/JARVIS_3.0_CONTRATO_EQUIPES.md` | contrato adapters |
| `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md` | estilo de fatias / prompts |
| `jarvis3/config/teams.yaml` | timeouts ask 360 / failover list |
| `jarvis3/adapters/code_agent/backend_antigravity.py` | start message + stream drain |
| `jarvis3/adapters/code_agent/adapter.py` | failover pós-resultado (não stall) |
| `jarvis3/jobs/runtime.py` | timeout → TIMED_OUT |
