# Jarvis 3.0 — Prompt: Memória de conversas (perfil + digest)

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Papel:** implementar. Não é revisão. Não abras OAuth (outro agente).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Decisões:** Rodrigo, 2026-11-30 — perfil durável + digest automático; Drive `Jarvis 3.0/memory/` é a cópia que o Rodrigo lê; cache local é a mesma árvore.  
**Living docs:** `docs/JARVIS_3.0_STATUS.md` · `docs/JARVIS_3.0_PROMPTS_PROXIMA_SESSAO.md` · `docs/JARVIS_3.0_GAP_E_PORTO.md` (a linha que cita `long_term.py` está **substituída** pela árvore markdown desta fatia).

---

## 0. Bloco pronto para colar

```text
MISSÃO (uma fatia — memória de conversas): no Jarvis 3.0, gravar sozinho um digest da sessão e um perfil durável (“lembra que…”). Na sessão Live SEGUINTE, injetar o perfil compacto + os últimos 2–3 digests. Busca de dias antigos e transcrições cruas ficam FORA. Sem commit a menos que o Rodrigo peça.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ uma linha em docs/JARVIS_3.0_STATUS.md quando a fatia fechar). jarvis2.0/ e Jarvis_base/ CONGELADOS — podes LER Jarvis_base/Mark-LVI-main/memory/memory_manager.py só como referência de comportamento. Não copies esse arquivo para jarvis3/. Não cries jarvis3/memory/long_term.py nem long_term.json (não existem; a árvore markdown abaixo substitui o GAP que citava long_term.py).

PROIBIDO: ler, copiar, imprimir ou mover credenciais. Não abras C:\Users\Rodrigo Bergenthal\Desktop\credencias.txt nem %LOCALAPPDATA%\Jarvis3\secrets\ (oauth_client.json, token.json). Outro agente trata o OAuth. Nunca coloques client id, secret ou token em código, teste, log ou doc. Testes não abrem oauth_client.json e não usam rede.

DECISÕES TRAVADAS (Rodrigo, 2026-11-30):
1) Esta fatia = digest automático no fim da sessão + perfil durável. Injetar perfil + últimos 2–3 digests na PRÓXIMA sessão Live. Fora: busca full-text de dias antigos e transcrição crua no prompt.
2) Gravar sozinho no shutdown da app e após um idle longo, E quando o Rodrigo disser “lembra que…”. O digest existe sem a frase “salva no Drive”.
3) Cópia que o Rodrigo lê: Google Drive, pasta Jarvis 3.0/memory/ (planos futuros seriam Jarvis 3.0/plans/ — esta fatia NÃO escreve plans/). Cache de trabalho: o mesmo data_dir da app. Árvore igual, não um segundo sistema. O JSONL do Session Ledger fica local e NÃO sobe. Sobe só markdown já sanitizado. Segredos nunca vão ao Drive (sanitize_text_for_drive já existe). Não cries a pasta à mão: usa ensure_folders / ensure_folder_tree. drive.file só vê arquivos que a app criou.

ÁRVORE (trava; ajuste mínimo só se o código obrigar):
Drive: Jarvis 3.0/memory/profile.md
       Jarvis 3.0/memory/sessions/YYYY-MM-DD.md
       Jarvis 3.0/memory/index.md
Local: {data_dir}/memory/ com os mesmos caminhos relativos (profile.md, sessions/YYYY-MM-DD.md, index.md).
Nota de código: data_dir em jarvis3/app.py é {workspace}/data (DEFAULT_ROOT_DIR = pai de jarvis3/), ao lado de data/ledger/. Não cries jarvis3/data/ paralelo. data/ já está no .gitignore — não forces esse cache para o git.

HOJE NO CÓDIGO (não reinventar; não contradizer):
- load_system_prompt() só concatena system_core.md + mode_companion.md + mode_foreman.md. Memória NÃO entra aí hoje. O bloco compacto acrescenta-se na montagem de system_instruction em app.py (argumento do LiveClient), por função pura testável. Não leias data/memory dentro de load_system_prompt() — os testes de prompt não podem depender da máquina.
- [SESSION RECOVERY] (jarvis3/ledger/recovery.py, build_recovery_block) só no reconnect, via client content, quando não há resumption handle (voice/host.py handle_disconnect). Não mistures o perfil nem o digest nesse bloco. Não mudes MAX_RETAINED_TURNS=6 (ledger/store.py): isso limita o estado projetado para recovery. O JSONL data/ledger/{YYYY-MM-DD}_{session_id}.jsonl (session_id = uuid4().hex[:8] em app.py) guarda a sessão inteira. O digest lê os eventos user_said e jarvis_spoke DESSE arquivo (payload.text), não só project_state().turns.
- jarvis3/memory/__init__.py exporta só ProjectContextManager + ResolveResult. O perfil de pessoa não é projects.json. Não substituas o ProjectContextManager.
- Drive: google/drive.py upload_text grava um arquivo direto dentro de memory|research|plans|artifacts e faz sempre files().create (duplica se o nome já existir). ensure_folder_tree só cria a raiz "Jarvis 3.0" e as 4 subpastas de google.yaml. drive_sync (save_text / ensure_folders / status) fica degraded sem oauth_client.json e não derruba o boot. sanitize_text_for_drive bloqueia .env, tokens, JWT-like, deny_basenames e deny_substrings.
- Referência 2.0 (só comportamento, arquivo congelado): categorias identity, preferences, projects, relationships, wishes, notes; PROMPT_CORE_CHARS=900; PROMPT_INDEX_CHARS=420; PROMPT_MAX_PER_CATEGORY=6; remember/forget; resumo de sessão curto. Orçamento desta fatia: cerca de 900 caracteres de núcleo + 420 de índice. Não despes transcrições na system instruction.

FAZ (só isto):
1) Store local em jarvis3/memory/ (módulo novo, por exemplo conversation.py; exporta no __init__.py sem remover ProjectContextManager). Markdown parseável. Sem JSON paralelo.
   - profile.md com secções identity, preferences, projects, relationships, wishes, notes. Cada facto é chave + valor (teto ~380 caracteres). remember faz upsert; forget apaga a chave. Categoria fora do enum cai em notes.
   - sessions/YYYY-MM-DD.md: digest curto em pt-BR com Decisões, Assuntos em aberto, Próximo passo. Uma secção por flush (hora + session_id). Se o conteúdo não mudou, não reescrevas o dia. Teto por secção e pelo arquivo do dia (corta secções mais antigas).
   - index.md: índice legível (chaves do perfil + datas de sessão).
   - Digest DETERMINÍSTICO a partir dos turnos. Sem chamada extra ao Gemini e sem rede. Entrada limitada (últimos 40 turnos ou cerca de 8k caracteres). Sessão sem user_said não gera digest. Se um turno disparar sanitize_text_for_drive, omite esse turno do markdown: o segredo não fica no .md e não sobe.
2) Quando gravar: no início de JarvisApp.shutdown() (escrita local primeiro; falha de upload não aborta o shutdown que já existe) e após idle longo. Constante IDLE_FLUSH_S = 1200 (20 min sem user_said/jarvis_spoke novos desde o último flush), relógio injetável — os testes não dormem 20 min. remember/forget grava na hora. Não esperes “salva no Drive” para o digest existir.
3) Na montagem da system_instruction (arranque / próxima sessão Live): injeta o bloco compacto lido SÓ do cache local, para a voz arrancar offline. Núcleo ≤ ~900 caracteres (identidade sempre; o resto por recência; no máximo ~6 itens por categoria). Índice ≤ ~420 caracteres (só os nomes que não couberam no núcleo). Por cima disso, os últimos 2 ou 3 digests, cada um com teto curto. Sem transcript. Não baixes o Drive no boot para montar o prompt — o cache local manda. O texto para o modelo pede uso natural; o índice são nomes sem valor: não inventar o valor e não dizer que pesquisou dias antigos. Um remember no meio da sessão vale pelo retorno da tool; o prompt Live só refresca na próxima montagem de system_instruction. Não reescrevas a system instruction no meio do áudio.
4) Se o OAuth estiver autorizado, depois da escrita local sobe o markdown sanitizado em background. A voz e o microfone não esperam o upload. Usa DriveClient / DriveSyncAdapter que já existem. Estende o mínimo, sem alargar o scope drive.file:
   - a app cria a pasta filha sessions debaixo de memory/ pela mesma API de ensure_subfolder (ninguém cria pasta à mão);
   - upsert por nome para profile.md, index.md e sessions/YYYY-MM-DD.md (update se a app já criou esse nome naquela pasta; senão create). save_text de artifacts com nome único continua create-only.
   Sem OAuth ou health degraded: fica no cache local, a app não cai, e o idle não narra “sincronizando”. No shutdown, timeout curto; exceção de Drive não derruba a app.
5) Tool síncrona, no mesmo estilo de project_context (não é job longo de JobRuntime). Nome: profile_memory. Commands: remember | forget. Parâmetros: command, category (enum das 6), key, value (obrigatório em remember). Liga em build_tool_declarations(), na lista de ferramentas de system_core.md, numa frase curta de mode_foreman.md, e no router.py (frozenset próprio, tratado antes do dispatch de equipas). “lembra que…” e “esquece que…” chamam profile_memory, não drive_sync. forget é imediato, sem ConfirmPolicy. Acrescenta "profile_memory" a EXPECTED_TOOLS em jarvis3/tests/test_p06_prompts_telemetry.py — esse teste exige o nome no prompt concatenado e no conjunto de declarations. A string "memory" sozinha não serve: system_core.md já cita a subpasta memory do Drive.
6) Testes novos offline em jarvis3/tests/test_memory_conversation.py. Drive falso no estilo de jarvis3/tests/test_drive_sync_p11.py. tmp_path. Relógio falso. Sem rede. Sem oauth_client.json. Cobre: remember/forget no profile.md; bloco dentro de ~900 + ~420 e sem transcript; digest no shutdown e no idle; últimos 2–3 digests injetados; upload só do markdown sanitizado no caminho memory/ e memory/sessions/; conteúdo que o sanitize bloqueia não sobe; OAuth ausente mantém o local e não levanta; o retorno de remember não espera um Drive lento. Suíte anterior continua verde.

NÃO FAZ / NÃO REGREDIR:
- Tool de recall ou search de dias antigos e de transcrições. Não-objetivo explícito. O índice não manda chamar recall.
- Upload do JSONL do ledger. Mudar recovery, handle_disconnect ou MAX_RETAINED_TURNS.
- Criar pastas Drive à mão. Alargar scopes OAuth. Mexer em Calendar, browser, Colab, HUD, barge-in, EchoGuard ou no writer de TTS.
- PyQt6 fora de jarvis3/hud/. Este módulo não importa PyQt6.
- Voz bloqueada à espera de upload. O contrato JobRuntime das tools que já são jobs permanece (drive_sync save_text / status / ensure_folders continua cancelável).
- Enfraquecer sanitize. Tocar jarvis2.0/ ou Jarvis_base/. Segredos no git. Commit.

ACEITE:
- [ ] profile.md local com as 6 categorias; remember/forget faz round-trip; a categoria projects do perfil não mexe em ProjectContextManager / projects.json
- [ ] Digest pt-BR (Decisões, Assuntos em aberto, Próximo passo) no shutdown e no idle com relógio injetável; sem user_said não escreve arquivo
- [ ] system_instruction da sessão seguinte leva núcleo ≤ ~900, índice ≤ ~420 e os últimos 2–3 digests; load_system_prompt() não lê data/memory; [SESSION RECOVERY] no reconnect continua igual
- [ ] Com Drive falso autorizado: upsert sanitizado em Jarvis 3.0/memory/ e memory/sessions/; sem OAuth a app sobe e o cache local permanece
- [ ] Tool profile_memory remember|forget ligada em loader.py, system_core.md, mode_foreman.md e router.py; EXPECTED_TOOLS atualizado
- [ ] pytest offline verde, sem rede e sem oauth_client.json; a voz não espera o upload
- [ ] STATUS com uma linha a dizer que a fatia de memória ficou em código (ou o que falhou). Sem commit.
```

---

## 1. Como o Rodrigo usa

1. Gemini Neon (swarm) · cola **só a §0**.
2. Não anexa `credencias.txt`, `oauth_client.json` nem `token.json`.
3. Código a apontar, se o Neon pedir contexto: `jarvis3/app.py`, `jarvis3/ledger/store.py`, `jarvis3/ledger/recovery.py`, `jarvis3/config/prompts/loader.py`, `jarvis3/config/prompts/system_core.md`, `jarvis3/google/drive.py`, `jarvis3/adapters/drive_sync.py`, `jarvis3/memory/__init__.py`. O 2.0 é só leitura: `Jarvis_base/Mark-LVI-main/memory/memory_manager.py`.
4. Smoke de voz com Drive real fica para quando o outro agente tiver o OAuth. Esta fatia tem de passar offline antes disso.

---

## 2. Fora desta fatia

Recall de dias antigos, transcrição crua no Drive, download do Drive no boot, `plans/`, Gmail, e qualquer mudança de scope OAuth.

---

*Prompt de implementação — memória de conversas — escrito 2026-11-30 — não implementado.*
