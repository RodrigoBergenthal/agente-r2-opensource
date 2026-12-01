# Jarvis 3.0 — Prompt: pesquisa web rápida + profunda

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Papel:** implementar. Não é revisão.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Decisões:** Rodrigo, 2026-11-30 — CloakBrowser fora. Hermes e OpenBot não cuidam de pesquisa. A melhoria fica em `web_research`.

---

## 0. Bloco pronto para colar

```text
MISSÃO (uma fatia — pesquisa web em dois tempos): o Jarvis responde fato atual com uma pesquisa RÁPIDA que já traz fontes, e oferece uma pesquisa PROFUNDA. A profunda só roda se o Rodrigo pedir (ou disser sim). Sem commit a menos que o Rodrigo peça.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ uma linha em docs/JARVIS_3.0_STATUS.md quando a fatia fechar). jarvis2.0/ e Jarvis_base/ CONGELADOS.

PROIBIDO: CloakBrowser, stealth browser, proxy, chave de licença de terceiro. Não substituas o container browser_control. Não mandes pesquisa para hermes_squad, openbot_builder, dispatch_team nem docs_bot. Não abras %LOCALAPPDATA%\Jarvis3\secrets\ nem credenciais. Testes sem rede real (backends falsos). Sem commit.

DECISÕES TRAVADAS (Rodrigo, 2026-11-30):
1) Pesquisa é do adapter web_research. Hermes/OpenBot são equipas de construir app (build_app, HTTP em 127.0.0.1:8780/8781, confirmação Nível 1, timeout longo). Não estão no ar e não são o caminho da voz.
2) browser_control continua só para interação explícita (abrir URL, clicar, preencher). Esta fatia não mexe nele.
3) Dois tempos na MESMA tool web_research, parâmetro depth já declarado (quick | deep) e já copiado para metadata pelo router — hoje o adapter IGNORA depth. Isso é o bug.
4) Rápida: resposta curta com data e 2–3 fontes (título + URL). A voz oferece aprofundar. Profunda: só sob pedido; abre até 3 páginas públicas distintas e devolve síntese com concordâncias, divergências e datas. Sem upload ao Drive nesta fatia. Sem browser.

HOJE NO CÓDIGO (não reinventar):
- jarvis3/adapters/web_research/adapter.py: _resolve_mode não lê metadata["depth"]. mode default = "search". _mode_search pega no máximo 5 hits DuckDuckGo e, se o texto for fino, Gemini grounding (teto 12s) e PARA. Não abre as páginas. _mode_research é outro modo, só se metadata.mode == "research"; a tool Live não manda mode, manda depth.
- fetch_page + html_to_markdown + validate_public_url (SSRF) JÁ EXISTEM. A profunda reutiliza esse fetch. Não cries outro HTTP client.
- providers.py: DuckDuckGoSearchBackend e GeminiGroundingBackend são injetáveis. Testes usam fakes. Não cries rede real.
- config/prompts/loader.py declara web_research(query, depth=quick|deep). system_core.md manda pesquisa rápida para web_research. mode_companion.md diz para evitar ferramenta em pergunta conceitual — mantém isso, e ACRESCENTA a exceção de fato atual.
- router.py já coloca "depth" em metadata. Não mudes o contrato JobRuntime.

FAZ (só isto):
1) Honrar depth.
   - quick (default se depth ausente): busca (DDG até 5) + grounding se o resultado for fino ou sem URL. O texto devolvido lista 2 ou 3 fontes com título e URL. voice_summary em pt-BR, 2–4 frases, e termina oferecendo a pesquisa profunda (“Quer que eu aprofunde?”). Não despeja a página inteira na voz.
   - deep: a partir da query, junta resultados (até 8), escolhe até 3 URLs http(s) públicas distintas (validate_public_url; SSRF continua bloqueado), faz fetch_page de cada uma (reusa o caminho que já existe; falha de uma URL não derruba as outras) e monta uma síntese: o que as fontes concordam, o que divergem, a data quando aparecer, e a lista de URLs. Se nenhuma página abrir, devolve as URLs e diz que não conseguiu ler o corpo. voice_summary curto; o corpo longo vai no artefato/outcome para o HUD, marcado <<<UNTRUSTED>>>.
2) Prompts.
   - system_core.md e mode_foreman.md: fato atual (preço, notícia, lançamento, data, “o que está valendo agora”) chama web_research com depth=quick ANTES de responder de cabeça. Depois do retorno rápido, oferece a profunda. Se o Rodrigo disser sim / “aprofunda” / “pesquisa a fundo”, chama de novo com depth=deep. Pergunta conceitual sem necessidade de fonte continua sem ferramenta.
   - Frase explícita: nunca uses dispatch_team, Hermes ou OpenBot para pesquisar na web.
3) Testes offline em jarvis3/tests/ (estende os de web_research que já existem, ou arquivo novo test_web_research_depth.py). Backends e fetch falsos. Sem rede. Cobre: depth quick não chama fetch; depth quick traz URLs e a oferta de aprofundar; depth ausente = quick; depth deep busca no máximo 3 páginas e ignora URL privada/SSRF; uma página que falha não apaga as outras; o prompt concatenado contém a regra de fato atual e a proibição de Hermes/OpenBot para pesquisa. Suíte anterior de web_research continua verde.
4) Uma linha no STATUS: fatia de pesquisa rápida+profunda em código (testes). Sem commit.

NÃO FAZ:
- CloakBrowser, Playwright novo, troca de container, proxy, CAPTCHA.
- Enviar pesquisa ao Hermes, OpenBot, docs_bot ou Colab.
- Upload da pesquisa ao Drive (fica para outra fatia).
- Mudar barge-in, HUD, memória, OAuth, Calendar.
- Enfraquecer o bloqueio SSRF.

ACEITE:
- [ ] depth=quick devolve fontes com URL e a oferta de aprofundar, sem fetch de página
- [ ] depth=deep lê até 3 páginas públicas e sintetiza; SSRF continua bloqueado
- [ ] Pergunta de fato atual no prompt obriga web_research; Hermes/OpenBot ficam de fora
- [ ] pytest offline verde, sem rede
- [ ] STATUS com uma linha. Sem commit.
```
