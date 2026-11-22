# Jarvis 3.0 — Prompt: DOC HYGIENE (archive obsolete prompts & stale mds)

**Modelo:** Gemini Neon (**swarm ok**) **ou** Cursor — **uma** micro-fatia docs.  
**Pré-requisito:** Island MVP FIELD OK + Island Hygiene Audit DONE (2026-11-21). Rodrigo: *"tomorrow we continue; hygiene anything no longer used — past .md prompts etc."*  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Living docs:** `docs/JARVIS_3.0_STATUS.md` · `docs/JARVIS_3.0_ROADMAP.md` · `docs/JARVIS_3.0_DECISOES_ABERTAS.md` · `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md`  
**Intent:** limpar `docs/` — inventário KEEP vs ARCHIVE → mover prompts DONE para `docs/archive/prompts/` (default) **ou** delete se Rodrigo preferir. **Não** apagar sem confirmação explícita do Rodrigo no board.  
**Escopo:** **docs only**. Não tocar `jarvis3/` salvo um path de doc quebrado (ex. link morto no STATUS). Sem commit unless asked. Opção B.

---

## 0. Bloco pronto para colar

```text
MISSÃO (DOC HYGIENE — inventário + archive; NÃO delete sem OK Rodrigo): limpar docs/ de prompts de fatias DONE e mds stale. Default = mover para docs/archive/prompts/ (criar pastas se preciso). Delete só se Rodrigo disser "delete" no board. Sem commit unless asked.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só docs/ (+ docs/archive/...). jarvis2.0/ CONGELADO. jarvis3/ NÃO tocar salvo path de doc quebrado.
Zero secrets. Sem código de features, OAuth, Colab, Island Coucou-parity nesta sessão.

═══════════════════════════════════════════════════════════════
0) BOARD FIRST — inventário completo (ANTES de mover/apagar)
═══════════════════════════════════════════════════════════════
Lista TODOS os ficheiros docs/JARVIS_3.0_PROMPT_*.md + outros mds candidatos.
Para cada um: KEEP | ARCHIVE | DELETE? | NOTA (1 linha).
Apresenta tabela no board e ESPERA OK do Rodrigo antes de mover/apagar em massa.
Se Rodrigo não responder à escolha archive vs delete: DEFAULT = ARCHIVE (mover), nunca delete silencioso.

═══════════════════════════════════════════════════════════════
1) Inventário preliminar (candidatos — validar no board)
═══════════════════════════════════════════════════════════════

LIKELY ARCHIVE → docs/archive/prompts/ (fatias DONE; prompts já executados):
- docs/JARVIS_3.0_PROMPT_P1_1_OAUTH_DRIVE.md
- docs/JARVIS_3.0_PROMPT_P1_1B_DRIVE_PASTA.md
- docs/JARVIS_3.0_PROMPT_P1_2_BROWSER_DOCKER.md
- docs/JARVIS_3.0_PROMPT_P1_2B_BROWSER_HOTFIX.md
- docs/JARVIS_3.0_PROMPT_P1_2C_BROWSER_EXTRACT.md
- docs/JARVIS_3.0_PROMPT_P1_2D_DDG_CAPTCHA_NARRATION.md
- docs/JARVIS_3.0_PROMPT_P1_3_EQUIPES_YAML.md
- docs/JARVIS_3.0_PROMPT_P1_4_WORKSPACE_OPTIN.md
- docs/JARVIS_3.0_PROMPT_ISLAND_HYGIENE_AUDIT.md  (audit DONE; report KEEP)
- docs/JARVIS_3.0_PROMPT_REVISAO_CODE_AGENT.md    (P0 histórico)
- docs/JARVIS_3.0_PROMPT_VOICE_PLAYBACK_REVIEW.md (opcional; áudio field PASS — archive se Rodrigo confirmar "review done/skip")

KEEP (living / referência ativa):
- docs/JARVIS_3.0_STATUS.md
- docs/JARVIS_3.0_ROADMAP.md
- docs/JARVIS_3.0_DECISOES_ABERTAS.md
- docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md
- docs/JARVIS_3.0_PROMPT_DOC_HYGIENE.md          (este prompt — KEEP até fechar; depois archive)
- docs/JARVIS_3.0_ISLAND_RESEARCH.md             (histórico útil Island)
- docs/JARVIS_3.0_ISLAND_HYGIENE_REPORT.md       (histórico útil audit)
- docs/JARVIS_3.0_PROMPT_DASHBOARD_DYNAMIC_ISLAND.md  (KEEP se ainda referência Coucou-parity sob demanda; senão ARCHIVE — perguntar Rodrigo)
- Planejamento vivo/ref: ARQUITETURA, CONTRATO_EQUIPES, GOOGLE_E_CONTAINERS, GAP_E_PORTO, UI_E_UX, HIGIENE, AUDITORIA_2.0, REVISAO_P0 (KEEP unless Rodrigo marca stale)

ASK Rodrigo no board (não assumir):
- PROMPT_DASHBOARD_DYNAMIC_ISLAND.md → KEEP (ref Coucou) ou ARCHIVE?
- PROMPT_VOICE_PLAYBACK_REVIEW.md → ARCHIVE (review skip/done) ou KEEP?
- Secções P0.5.x históricas dentro de PROMPTS_PROXIMA_SESSAO.md → trim/mover texto para archive ou deixar?
- Outros mds sem uso recente (se houver) → KEEP / archive/ (não prompts/) / delete?

═══════════════════════════════════════════════════════════════
2) Execução (só após OK Rodrigo no board)
═══════════════════════════════════════════════════════════════
- Criar docs/archive/ e docs/archive/prompts/ se não existirem
- Mover (git mv se repo git; senão move filesystem) cada ARCHIVE → docs/archive/prompts/
- Opcional: docs/archive/README.md 5–10 linhas: "prompts DONE; living docs ficam em docs/"
- NÃO mexer em jarvis3/ code
- NÃO apagar STATUS / ROADMAP / DECISOES / PROMPTS_PROXIMA_SESSAO / Island research+report
- Atualizar links quebrados em STATUS / PROMPTS_PROXIMA_SESSAO / ROADMAP se apontarem para prompts movidos (apontar para archive/ ou remover ponteiro)
- Atualizar STATUS + PROMPTS_PROXIMA_SESSAO: DOC HYGIENE DONE; próximo = OAuth (creds) ou P2 Colab
- Sem commit unless asked

═══════════════════════════════════════════════════════════════
3) Acceptance
═══════════════════════════════════════════════════════════════
- [ ] Board inventário KEEP vs ARCHIVE (vs DELETE) revisto / OK Rodrigo
- [ ] Prompts DONE movidos para docs/archive/prompts/ (ou deleted só se pedido)
- [ ] Living docs intactos na raiz docs/
- [ ] Island research + hygiene report acessíveis (raiz ou archive/ com nota)
- [ ] Zero edits jarvis3/ (exceto se path doc quebrado — improvável)
- [ ] jarvis2.0/ intacto; zero secrets; sem commit unless asked
- [ ] STATUS + PROMPTS_PROXIMA_SESSAO atualizados (higiene DONE; next pipeline)

FIM. Uma fatia docs. Reporta paths movidos + o que ficou KEEP.
```

---

## 1. Notas para o executor

| Regra | Detalhe |
| --- | --- |
| Default | **Archive**, não delete |
| Código | Fora de escopo (`jarvis3/` intocado) |
| Commit | Só se Rodrigo pedir |
| Coucou / OAuth / Colab | Não implementar nesta fatia |
| Após higiene | Pipeline volta a OAuth smoke (creds) ou P2 Colab |

---

## 2. Snapshot `docs/JARVIS_3.0_PROMPT_*.md` (2026-11-21 noite)

| Ficheiro | Preliminar |
| --- | --- |
| `PROMPT_DOC_HYGIENE.md` | **KEEP** (este) |
| `PROMPT_DASHBOARD_DYNAMIC_ISLAND.md` | **ASK** (ref Coucou vs archive) |
| `PROMPT_ISLAND_HYGIENE_AUDIT.md` | **ARCHIVE** (DONE; report KEEP) |
| `PROMPT_P1_1_OAUTH_DRIVE.md` | **ARCHIVE** |
| `PROMPT_P1_1B_DRIVE_PASTA.md` | **ARCHIVE** |
| `PROMPT_P1_2_BROWSER_DOCKER.md` | **ARCHIVE** |
| `PROMPT_P1_2B_BROWSER_HOTFIX.md` | **ARCHIVE** |
| `PROMPT_P1_2C_BROWSER_EXTRACT.md` | **ARCHIVE** |
| `PROMPT_P1_2D_DDG_CAPTCHA_NARRATION.md` | **ARCHIVE** |
| `PROMPT_P1_3_EQUIPES_YAML.md` | **ARCHIVE** |
| `PROMPT_P1_4_WORKSPACE_OPTIN.md` | **ARCHIVE** |
| `PROMPT_REVISAO_CODE_AGENT.md` | **ARCHIVE** |
| `PROMPT_VOICE_PLAYBACK_REVIEW.md` | **ASK** (field PASS; review opcional) |

---

*Prompt vivo para a sessão de higiene — sem delete nesta noite; executar amanhã com board OK.*
