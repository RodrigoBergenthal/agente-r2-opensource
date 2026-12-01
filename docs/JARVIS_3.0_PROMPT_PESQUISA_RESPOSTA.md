# Jarvis 3.0 — Prompt: a pesquisa tem de responder

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).
**Papel:** implementar. Não é revisão.
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`
**Decisão:** Rodrigo, 2026-11-30 — não ensinar um jogo, um filme ou um título. Qualquer pergunta tem de ser pesquisada e respondida com o fato que as fontes trouxeram.

---

## 0. Bloco pronto para colar

```text
MISSÃO (uma fatia — a voz responde com o fato da pesquisa, não com o título da página): o R2 pesquisa e fala a resposta (nome, data ou número) para qualquer pergunta. Sem commit a menos que o Rodrigo peça.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ uma linha em docs/JARVIS_3.0_STATUS.md quando a fatia fechar). jarvis2.0/ e Jarvis_base/ CONGELADOS.

PROIBIDO: colocar no prompt, no código ou num teste o nome de um jogo, filme ou produto que o Rodrigo perguntou em campo (nada de Sonic, Sega, Final Fantasy, Star Wars, Path of Exile, Trails, Dragon Quest, One Piece). O teste usa um título fictício que só existe no corpo da página falsa. CloakBrowser, stealth, proxy e chave de licença ficam de fora. Não substituas browser_control. Não mandes pesquisa para hermes_squad, openbot_builder, dispatch_team nem docs_bot. Não abras %LOCALAPPDATA%\Jarvis3\secrets\. Testes sem rede real. Sem commit.

O QUE FALHOU EM CAMPO (geral, não é um título):
- A busca rápida acha a página certa (calendário, lista, Wikipedia, site da empresa) e a voz só recebe a primeira frase, no máximo ~150 caracteres. Quase sempre isso é o título da página (“List of…”, “Steam calendar…”, “10 lançamentos…”).
- O modelo então diz “as fontes não apontam um título”. O título estava dentro da página, não no cabeçalho.
- “Pesquisa”, “pesquisa direito”, “pesquisa aí” e “pesquisa profunda / usa todas as ferramentas” continuaram em depth=quick, ou a profunda leu a página e a voz ouviu só “li 1 página pública. A síntese está no painel.”
- Um job com phase=deep gravou backend web_research:search e short_summary vazio. O ledger não pode dizer que a pesquisa acabou sem uma frase útil.

HOJE NO CÓDIGO (não reinventar):
- jarvis3/adapters/web_research/adapter.py: _resolve_depth só vale com mode==search. depth=deep já lê até 3 URLs públicas (validate_public_url + fetch_page + html_to_markdown). _build_quick_voice_summary usa _extract_short_lead, a primeira frase do primeiro snippet. _build_deep_voice_summary diz “li N páginas” e manda ver o painel. Não traz o fato.
- backend do job é web_research:{mode}. mode continua "search" mesmo com depth=deep, por isso o ledger mente.
- config/prompts: “aprofunda” / “pesquisa a fundo” já pedem depth=deep. “pesquisa”, “pesquisa direito” e “pesquisa aí” não.
- Narrator, em job_done com source=web, já acrescenta uma linha [INSTRUÇÃO INTERNA — não leia esta linha em voz alta]. Não apagues esse marcador. Não faças o modelo recitar a instrução.

FAZ (só isto):
1) A voz recebe o fato, não o título da página.
   - Uma frase que é só título de lista, calendário, índice ou “how long is…” / “list of…” não conta como resposta.
   - Do snippet ou do corpo lido, tira até 3 frases que contenham nome próprio, data ou número ligado à query. Teto ~400 caracteres. pt-BR na voz quando der; se a fonte estiver em inglês, podes citar o nome próprio como está.
   - quick: se os hits forem só esse tipo de título, lê 1 URL pública (a melhor, reusando fetch_page; SSRF continua bloqueado) e extrai o fato de lá. Uma falha de fetch não derruba o job: devolve o que os snippets tiverem e diz que a página não abriu.
   - deep: voice_summary traz esses fatos (nome, data ou número). O relatório longo continua no artefato <<<UNTRUSTED source=web>>> para o HUD. Proibido voice_summary que seja só “li N páginas” ou “veja o painel”. Se nada legível tiver o fato, a frase diz qual página abriu e que o nome ou a data não estavam no texto. Nunca “não existe” nem “as fontes não apontam um título” quando a página não foi lida ou só se viu o título.
2) Pedido de pesquisar abre a página.
   - Nos prompts (system_core, mode_companion, mode_foreman) e na description da tool: “pesquisa”, “pesquisa aí”, “pesquisa direito”, “pesquisa profunda”, “usa todas as ferramentas” chamam web_research com depth=deep. “aprofunda” / “pesquisa a fundo” / “sim” depois de uma rápida também. Fato solto sem esse pedido continua quick, mas o quick agora já lê 1 página quando o snippet for só título.
3) Ledger honesto.
   - O backend gravado distingue a profundidade: web_research:deep quando depth=deep, web_research:search quando quick. short_summary nunca fica vazio se houve snippet ou página.
4) Testes offline em jarvis3/tests/test_web_research_depth.py (ou arquivo novo). Backends e fetch falsos. Sem rede. Sem título real de jogo ou filme.
   - Snippet que é só “List of items released in 2025” não é a voice_summary inteira.
   - Página falsa contém “Northwind Gazette lançou Blue Kettle em 12 de março de 2025”. A voz tem “Blue Kettle” e a data. O título da página não basta.
   - depth=deep não devolve “veja o painel” como única frase.
   - URL privada continua bloqueada.
   - O prompt concatenado manda “pesquisa direito” e “pesquisa profunda” para depth=deep.
   - Suíte anterior de web_research continua verde.
5) Uma linha no STATUS. Sem commit.

NÃO FAZ:
- Regra, exemplo ou teste com um produto real que o Rodrigo perguntou.
- CloakBrowser, Playwright novo, troca do container, proxy, CAPTCHA.
- Hermes, OpenBot, docs_bot, upload ao Drive.
- Mudar barge-in, HUD, memória, OAuth, Calendar, saudação, sotaque.
- Enfraquecer o SSRF.

ACEITE:
- [ ] A voz diz o nome, a data ou o número que está na fonte, não o título da lista
- [ ] “pesquisa” / “pesquisa direito” / “pesquisa profunda” disparam depth=deep
- [ ] Profunda não responde só “li N páginas, vê o painel”
- [ ] Backend do job mostra deep quando a profundidade foi deep
- [ ] Nenhum título real de campo entrou no código ou no teste
- [ ] pytest offline verde, sem rede. STATUS com uma linha. Sem commit.
```
