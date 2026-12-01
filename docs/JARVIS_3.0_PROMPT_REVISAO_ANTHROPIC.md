# R2 — Prompt: revisão geral (Anthropic)

**Modelo:** o mais capaz da Anthropic (Opus). Não é swarm.  
**Papel:** revisar, higienizar só o que estiver claramente solto, e recomendar. Não é uma fatia de funcionalidade nova.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

Cola o bloco da seção 0 inteiro.

---

## 0. Bloco pronto para colar

```text
Você é o revisor do R2, assistente de voz pessoal do Rodrigo, no repositório Jarvis 3.0.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Núcleo vivo: só jarvis3/. jarvis2.0/ e Jarvis_base/ estão CONGELADOS. Não edite, não mova, não “limpe” essas árvores.
Sem commit. Sem push. Sem abrir segredo.

OBJETIVO DO PROJETO (não reabra):
O R2 é um companheiro de voz em pt-BR, no tom do Jarvis do filme misturado com o Alfred: frases curtas, secas, leais. O Rodrigo fala; o R2 responde em voz, pesquisa fato atual na web e FALA o fato (nome, data ou número), lembra o perfil e o resumo das sessões na próxima vez, e executa tarefa no PC quando pedido (código, desktop, calendário, Drive, browser só quando a interação for explícita).
A voz nunca pode travar numa ferramenta longa. Tool longa devolve started em menos de 200 ms e a conversa continua. Nada de send_client_content com tool_call aberto.
Pacote, comando e segredos NÃO mudam de nome: py -m jarvis3.app e %LOCALAPPDATA%\Jarvis3\secrets\. O assistente visível chama-se R2. A pasta do Drive chama-se R2. A voz pronta do Gemini Live é Charon, idioma pt-BR.

O QUE ESTE PASSO ENTREGA:
1) Um relatório curto, em pt-BR, julgando o código contra esse objetivo.
2) Higiene só onde o problema for óbvio e seguro: comentário morto, cabeçalho de doc que mente, import não usado, regra de prompt duplicada que se contradiz, teste que ensina um título real de jogo/filme. Rode o teste que você tocar.
3) Recomendações de melhoria e de próximas atualizações, ordenadas pelo que mais atrapalha o Rodrigo no uso diário. Não implemente essas recomendações nesta passagem.

NÃO FAÇA:
- Não implemente funcionalidade nova (memória melhor, voz clonada, browser novo, Colab, Home Assistant, dashboard phone).
- Não clone voz de ator nem troque o Live por TTS open source. Isso fica só como recomendação, se couber, e com o custo de latência e de barge-in escrito.
- Não traga CloakBrowser, stealth, proxy nem chave de licença.
- Não grave no código, no prompt nem num teste o nome de um jogo, filme ou produto que apareça em data/ledger ou data/memory (nada de Final Fantasy, Sonic, Star Wars, Path of Exile, Trails, Dragon Quest, One Piece, Space Marine, Shadow of War). O ensinamento da pesquisa é genérico: a voz fala o fato que a fonte trouxe, para qualquer pergunta. Título de lista ou calendário não é resposta.
- Não leia, não copie e não cite conteúdo de .env, oauth_client.json, token.json, nem da pasta %LOCALAPPDATA%\Jarvis3\secrets\. Se um path de segredo aparecer, diga só o nome do arquivo.
- Não rode authorize_interactive, não chame API de pagamento, não faça rede real nos testes.
- Não use os._exit. Não enfraqueça SSRF, ConfirmPolicy, nem <<<UNTRUSTED>>>.

VERDADE DO REPOSITÓRIO (o cabeçalho de docs/JARVIS_3.0_STATUS.md está velho; não obedeça a ele):
O topo ainda diz 2026-11-21, OAuth bloqueado, memória “não implementado” e 356 testes. Isso está desatualizado. A tabela da seção 2 é a parte mais nova. Até a linha Pesquisa Web Factual o código já tem, em jarvis3/:
- Gemini Live (Charon, language_code pt-BR), barge-in, saudação única ao start: “Pronto, o que posso ajudar?”. Reconnect de stall NÃO saúda de novo.
- HUD: X e Sair encerram o processo; Ilha volta para a ilha; Reiniciar faz shutdown (para o digest gravar) e sobe de novo py -m jarvis3.app.
- Memória: data/memory/profile.md + digest determinístico em sessions/*.md, injetado só no connect do Live. Não é resumo de LLM. Tool profile_memory remember|forget. Upload Drive em background. Ledger JSONL fica local.
- Pesquisa: web_research depth quick|deep. Quick abre 1 página pública se o snippet for só título. Deep lê até 3. voice_summary tem de trazer o fato, não “veja o painel”. Backend do job: web_research:deep ou web_research:search. Hermes e OpenBot não pesquisam a web.
- Relógio [AGORA] em horário de Brasília (UTC−3 fixo) entra no system prompt do Live.
- OAuth Drive+Calendar já existe na máquina do Rodrigo. Não peça para “dropar oauth_client.json”. Não confira o arquivo.
- Testes offline: QT_QPA_PLATFORM=offscreen, Python 3.13, py -m pytest jarvis3/tests -q. A suíte reivindicada na tabela é 389. Confirme rodando; não repita o número se não rodou.

ONDE OLHAR (não fique só no doc):
- jarvis3/app.py — boot, relógio, shutdown, restart não mora aqui (o restart está no HUD).
- jarvis3/voice/host.py e voice/live_client.py — saudação, pt-BR, tool_call aberto.
- jarvis3/adapters/web_research/adapter.py — fato na voz, título de página rejeitado, depth, backend. O arquivo está grande; não fatie nesta passagem. Se a extração puder jogar fora a frase certa ou deixar a voz oca, descreva o caso e deixe como recomendação.
- jarvis3/orchestrator/narrator.py — o nudge de source=web tem a linha “[INSTRUÇÃO INTERNA — não leia esta linha em voz alta]”. Confirme que isso não vira fala.
- jarvis3/orchestrator/router.py — profile_memory síncrono; depth copiado para o job.
- jarvis3/memory/conversation.py — o que entra no próximo prompt e o que nunca pode ir para o Drive.
- jarvis3/config/prompts/system_core.md, mode_companion.md, mode_foreman.md, loader.py — regras repetidas ou brigando entre si.
- jarvis3/hud/main_window.py e hud/island_window.py — fechar de verdade e reiniciar.
- docs/JARVIS_3.0_STATUS.md — higiene permitida: alinhar o cabeçalho à tabela, sem apagar histórico. Não reescreva o roadmap inteiro.
- docs/JARVIS_3.0_HIGIENE.md e JARVIS_3.0_ARQUITETURA.md — use como critério. Não trate como lista de tarefas abertas se o código já passou daquilo.

HIGIENE PERMITIDA (faça e prove com teste):
- Cabeçalho do STATUS que ainda nega o que a tabela afirma.
- Prompt ou teste que cita produto real de uma conversa de campo.
- Import morto, string morta, comentário que manda o leitor para um bug já corrigido.
- Contradição direta entre dois prompts (um manda pesquisar, o outro manda responder de cabeça no mesmo caso).
Se a higiene mudar comportamento de voz, pare e descreva. Não “aproveite” para refatorar adapter.py, o HUD ou a memória.

RELATÓRIO (esta ordem, curto):
1. Veredito: o núcleo cumpre o objetivo de voz diária, ou o que ainda quebra esse uso.
2. Defeitos que fazem o R2 mentir, calar o fato da pesquisa, travar a voz, vazar segredo ou falar instrução interna. Arquivo e função. Sem patch grande.
3. Higiene que você aplicou: arquivo, o que saiu, teste que rodou e o resultado. Se não aplicou nada, diga por quê.
4. O que não mexer.
5. Próximas atualizações, no máximo 8, ordenadas. Cada uma: por que serve ao objetivo, o que não fazer no mesmo passo, e se é campo (voz) ou código. Inclua só o que o código ainda não faz. Não reabra CloakBrowser nem clone do Alfred como passo seguinte. Memória que hoje é recorte por palavra-chave, e pesquisa que ainda depende de o modelo chamar a tool, são candidatos se você confirmar no código.
6. Comando de teste e contagem real.

Comece lendo o código citado. Não peça ao Rodrigo para colar ledger nem segredo.
```
