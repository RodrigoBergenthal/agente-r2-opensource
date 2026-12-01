# R2 — Revisão geral (2026-11-30, Cursor/Opus)

## 1. Veredito
Base sólida: contratos de job, ConfirmPolicy, SSRF e `<<<UNTRUSTED>>>` estão íntegros; 389 testes verdes. A pesquisa ainda falha em campo porque a voz nunca vê o conteúdo da página, só um resumo curto.

## 2. Defeitos
1. **Calar fato (principal).** `jarvis3/orchestrator/narrator.py` `_format_job_nudge`: desktop, browser e calendar anexam o trecho `UNTRUSTED` capado; `source=web` anexa só a dica. O Live recebe ~400 caracteres de `voice_summary` e não consegue raciocinar sobre a página (perguntas tipo "qual jogo parecido com X saiu").
2. **Falar instrução interna.** `jarvis3/voice/host.py` `flush_narrator` → `_send_nudge`: o nudge vai como texto de usuário sem moldura `[SYSTEM]`. O modelo já leu a dica em voz alta (ledger `17247cc8`, seq 135). A marca "não leia esta linha" reduz, não elimina.
3. **Mentir por memória.** `jarvis3/memory/conversation.py` `build_deterministic_digest`: entram falas do assistente (`jarvis_spoke`). Marcadores como `"vou "` e `"?"` capturam respostas erradas do R2 ("não me lembro desse jogo…") e as reinjetam na próxima sessão como "Assuntos em aberto"/"Próximo passo".
4. **Fonte errada no quick.** `jarvis3/adapters/web_research/adapter.py` `_mode_search_quick`: abre a primeira URL pública, sem preferir página com o fato; listas grandes podem ter o fato além de `_DEEP_MAX_PAGE_CHARS`.
5. **Responder antes da ferramenta.** Depende do modelo chamar `web_research`; não há gatilho local quando o usuário diz "pesquisa".

Não achado: vazamento de segredo, `os._exit`, título real em código/prompt/teste.

## 3. Higiene aplicada
- `jarvis3/hud/island_window.py`: import `Any` morto.
- `jarvis3/jobs/runtime.py`: import `Outcome` morto.
- `docs/JARVIS_3.0_STATUS.md` e `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md`: cabeçalho alinhado à tabela (389, OAuth autorizado, memória feita).
- `data/memory/profile.md` + `index.md`: removido `data_atual_conhecimento_r2` (data fixa vencida, contradiz `[AGORA]`).

## 4. O que não mexer
SSRF/`validate_public_url`, ConfirmPolicy, `<<<UNTRUSTED>>>`, `safe_send_client_content` (gate de tool inflight), relógio UTC−3 fixo (sem `tzdata`), saudação só no `start()`, scope check relaxado em `google/oauth.py`, árvores congeladas.

## 5. Próximas atualizações (ordem)
1. **Web nudge com trecho** — **FEITO (hotfix 2026-11-30)**: `source=web` anexa `cap_untrusted` (2500). Falta campo.
2. **Moldura `[SYSTEM]` nos nudges** — **FEITO (hotfix 2026-11-30)**: `_NUDGE_FRAME` quando o lote tem job (frase de retomada fica sem moldura). Falta campo.
3. **Digest só com falas do usuário** — **FEITO (2026-11-30)**: só `user_said` e sem `<<<UNTRUSTED`; `sessions/2026-11-30.md` antigo em `data/memory_archive/`. Falta campo.
4. **Quick escolhe página** — **FEITO (2026-11-30)**: `_rank_rows_for_fetch` + `_relevant_excerpt` (lê até 30k e manda a janela que bate com a pergunta; deep idem). Falta campo.
5. **Gatilho local "pesquisa…"** — **FEITO (2026-11-30)**: `extract_explicit_research_topic` + `maybe_start_explicit_research` (deep, sem mensagem extra); dedupe 20 s com a chamada do Live nos dois sentidos; frases vagas ficam com o Live. Falta campo.
   - **Grounding Google Search:** estava morto (`gemini-2.5-flash` aposentado, 404). No tier gratuito, Gemini 3+ não tem Google Search (429). Desligado em `teams.yaml` (`use_google_grounding: false`); só religar com faturamento (5.000/mês grátis no pago).
   - **Leitor (substituto, FEITO 2026-11-30):** `GeminiReaderBackend` (`gemini-3.5-flash-lite`, tier gratuito ~500/dia, sem busca embutida) lê snippets + página (até 12k no quick, 3 páginas no deep) e responde a pergunta com a data de hoje no prompt. Resposta vira o `voice_summary`; falha cai na extração antiga. Busca com "último/atual/hoje" ganha o ano corrente. Smoke real: Copa 2026 e Python 3.14 corretos; cotação em tempo real (páginas JS) ainda só traz link.
6. **Teste de campo roteirizado** — 10 perguntas factuais variadas, medir fato falado vs fonte. Campo.
7. **`tzdata`** — **FEITO (2026-11-30)**: `pyproject.toml` + `ZoneInfo("America/Sao_Paulo")` com fallback UTC−3.
8. **Deep research → Drive `R2/research/`** — salvar markdown. Código; depois dos itens 1–4.

### Extra (2026-11-30)
- **Busca em conversas passadas — FEITO:** `profile_memory` `command="recall"` (`query` e/ou `day`: hoje/ontem/dd/mm). `jarvis3/memory/recall.py` lê `data/ledger/*.jsonl` local (até 60 sessões, sem a sessão atual, sem `<<<UNTRUSTED`/`[SYSTEM]`/segredos), devolve trecho com contexto em `<<<UNTRUSTED source=memory>>>`. ~25–90 ms nos ledgers reais. Falta campo.

## 6. Teste
`$env:QT_QPA_PLATFORM="offscreen"; py -m pytest jarvis3/tests -q`
