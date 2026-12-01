# Jarvis 3.0 — Prompt: assistente R2 (nome, voz, personalidade)

**Modelo:** Gemini Neon (**swarm ok** internamente; **uma** micro-fatia).  
**Papel:** implementar. Não é revisão.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Decisões:** Rodrigo, 2026-11-30 — o assistente se chama **R2**, voz madura, jeito Jarvis do filme + Alfred. Menções que ele ou o Rodrigo leem deixam de dizer Jarvis. O pacote Python `jarvis3` não se renomeia nesta fatia.

---

## 0. Bloco pronto para colar

```text
MISSÃO (uma fatia — identidade R2): o assistente passa a se chamar R2, com voz mais grave e personalidade madura (Jarvis do Homem de Ferro + Alfred). Onde o texto é visto ou falado, “Jarvis” vira R2. Sem commit a menos que o Rodrigo peça.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ e os testes que assertam a string falada/HUD/Drive. jarvis2.0/ e Jarvis_base/ CONGELADOS — não apagues nem renomeies essas pastas. O nome Jarvis lá é o legado, não o assistente.

NÃO RENOMEAR (quebra o app ou o login):
- O pacote, os imports e o comando continuam jarvis3. py -m jarvis3.app permanece. Não movas a pasta jarvis3/.
- A pasta de segredos continua %LOCALAPPDATA%\Jarvis3\secrets\. Não movas oauth_client.json nem token.json. Não leias esses arquivos.
- Não faças replace cego de “jarvis” em identificadores Python (jarvis3, JarvisApp, nomes de teste).

O QUE TROCA DE NOME:
- Quem ele é: R2, assistente pessoal do Rodrigo. Não se apresenta como Jarvis. Se o Rodrigo chamar de Jarvis, responde como R2, uma vez, sem aula.
- Janela e ilha: título visível “R2” (não “Jarvis 3.0 — HUD”).
- Alias de projeto falado/badge: “R2”, sem desfazer o path do workspace.
- Drive: a pasta raiz que o app procura/cria passa a se chamar “R2”, com as mesmas subpastas memory, research, plans, artifacts. Se já existir a pasta “Jarvis 3.0” criada por este app (drive.file), RENOMEIA essa pasta para “R2” (files.update no nome) em vez de criar uma segunda vazia e perder profile.md / sessions. Se “R2” já existir, usa essa. Não cries pasta à mão. Segredos continuam fora do Drive.
- Frases de voz que citam o caminho: “Salvei em Drive → R2 / …”.
- Comentários e docstrings de usuário que só existem para dizer “Jarvis 3.0” podem dizer “R2”. Não é obrigatório varrer cada comentário interno se o comportamento e os testes não leem isso.

VOZ:
- jarvis3/config/settings.yaml live.voice_name deixa de ser "Puck" e passa a "Charon" (voz masculina mais grave do Gemini Live; não é clone do filme). reply_language continua pt-BR. O default no LiveClient, se hoje cai em Puck quando a config falta, também passa a Charon.

PERSONALIDADE (system_core.md, e uma frase curta em mode_companion.md e mode_foreman.md):
- Português do Brasil, frase curta, seca, leal. Antecipa o próximo passo útil. Humor contido, nunca piada longa.
- Não usa “opa”, “beleza”, “massa”, “show”, gíria de parceiro jovem.
- “Senhor” só de vez em quando, não em toda frase.
- Fatos atuais continuam obrigando web_research como já está. Memória, tools e contratos não mudam.
- O entrypoint técnico continua jarvis3/app.py. Ele pode dizer esse caminho. Não diga que o arquivo principal é main.py. jarvis2.0/ e Jarvis_base/ continuam congelados.

TESTES:
- Atualiza asserts que exigem a string “Jarvis 3.0” no prompt, no título da janela ou no nome da pasta Drive, para “R2”.
- Não quebres imports jarvis3.
- Sem rede, sem ler oauth. Suíte offline verde.
- Uma linha no docs/JARVIS_3.0_STATUS.md: assistente agora é R2, voz Charon. Sem commit.

ACEITE:
- [ ] Prompt diz que ele é R2 e descreve o tom maduro; não pede para se chamar Jarvis
- [ ] voice_name Charon em settings.yaml e no default do client
- [ ] HUD/título visível R2; Drive root configurado “R2”, com rename da pasta antiga “Jarvis 3.0” se ela for a que o app criou
- [ ] py -m jarvis3.app e a pasta de segredos Jarvis3 intactos
- [ ] pytest offline verde. Sem commit.
```
