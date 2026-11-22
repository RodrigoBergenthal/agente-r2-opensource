# Jarvis 3.0 — Brief de planejamento (Antigravity + Gemini Carbon · Swarm)

**Para:** Gemini Carbon (Antigravity)  
**Dono:** Rodrigo Bergenthal  
**Data:** 2026-11-21  
**Idioma:** português do Brasil (pt-BR)  
**Decisão de arquitetura (travada):** **Opção B** — núcleo 3.0 novo (voz + orquestrador + jobs + ledger) + **portar** tools/lições do 2.0 uma a uma. Não é fork cosmético do Mark LVI.

**Modularidade (Rodrigo, 2026-11-21):** manter adapters/equipas pluggáveis **para**, no futuro, **absorver módulos**, **fundir fatias** de OSS melhor, ou até **migrar o sistema completo** para uma base superior — levando o que for nosso (equipas, Google, HA, memória). Ver `docs/JARVIS_3.0_STATUS.md` §1.1. Não é escopo do P0.

**Objetivo deste ficheiro:** planear (e só depois implementar) um Jarvis 3.0 **renovado e otimizado** para o contexto total do Rodrigo — conversa nível Gemini/Copilot, orquestração multi-agente, Google AI Pro+, containers, UI útil, código limpo.

**Neste momento:** produzir os docs de plano. **Não** implementar o produto até o Rodrigo aprovar o plano.

---

## GUIA DO RODRIGO — como usar no Antigravity

### Resposta curta: análise **dentro** do prompt, em **duas fases**

Não faças “analisa o código” solto e depois “agora swarm” sem continuidade.  
O melhor é: **este brief já manda analisar** → o Carbon faz a análise → **tu aprovas** → aí o Swarm (ou a 2ª mensagem) gera o plano/docs.

| Fase | O que pedir | Swarm? | Saída |
| --- | --- | --- | --- |
| **Fase 1 — Análise** | Colar o brief + mensagem da §11.1 | Opcional (1 agente forte basta; swarm ok se quiseres paralelizar inventário) | `docs/JARVIS_3.0_AUDITORIA_2.0.md` (matriz + achados) |
| **Fase 2 — Plano** | “Aprovado. Segue §11.2 e gera os docs da §8” | **Sim — Swarm** | Arquitetura, roadmap, UI, Google, higiene, decisões abertas |
| **Fase 3 — Build** | Só depois de aprovares o plano | Swarm por fatias (P0, depois P1…) | Código do núcleo B + ports |

### Passo a passo

1. Abre o projeto **`Jarvis 3.0`** no Antigravity (pastas `jarvis2.0/` e `Jarvis_base/` visíveis).
2. Ativa **Gemini Carbon**.
3. **Fase 1:** cola a mensagem §11.1 (ou anexa este MD e diz “executa Fase 1”).
4. Lê a auditoria. Corrige o que estiver errado (ex.: “avatar fica”, “Home Assistant não Google Home”).
5. **Fase 2:** ativa **modo Swarm**, cola §11.2.
6. Revê os docs em `docs/`. Fecha as decisões abertas.
7. Só então: “implementa P0 do roadmap” (Fase 3 — fora deste brief até lá).

### Porquê assim

- Análise primeiro evita o Swarm inventar arquitetura em cima de código que não leu.
- Meter a análise **no brief** (não num chat solto) mantém o mesmo contrato nas duas fases.
- Swarm brilha na **Fase 2** (vários docs em paralelo). Na Fase 1, um agente focado costuma ser mais fiável; swarm na Fase 1 só se quiseres inventário paralelo por pasta.

---

## 0. Instruções para o Carbon (sempre)

Trata este MD como **fonte única de verdade**.

1. Lê `jarvis2.0/Mark-LVI-main/` a fundo; `Jarvis_base/` só como referência do Mark LVI original.
2. **Opção B está decidida** — não reabrir A vs B; detalha *como* executar B.
3. Classifica cada peça: **portar melhorado** / **fundir** / **matar** / **redesenhar no núcleo** / **adiar**.
4. Prioridade: voz estável + jobs + ledger + barge-in + pt-BR escrita + UI mínima útil.
5. Mapa Google além do óbvio; containers onde isolamento pagar o custo.
6. Entregáveis em `docs/` neste workspace, em pt-BR.
7. Não implementes o app até o Rodrigo mandar Fase 3.

### Pastas de contexto

| Pasta | Papel |
| --- | --- |
| `Jarvis_base/Mark-LVI-main/` | Base Mark LVI (referência) |
| `jarvis2.0/Mark-LVI-main/` | **Código atual 2.0** — inventário e porto |
| `docs/` (a criar) | Entregáveis do plano 3.0 |

### Ficheiros 2.0 obrigatórios na análise

- `main.py` — Live, barge-in (desligado), tool loop, keep-alive  
- `core/prompt.txt` — protocolo do orquestrador  
- `memory/session_memory.py` + `session_state.json`  
- `actions/cursor_agent.py`, `web_research.py`, `browser_control.py`, `agent_desktop.py`  
- `actions/project_context.py`, `ui.py`, `planejamento_melhoria.md`  
- `AGENTS.md` — regras de threading/Qt  

---

## 1. Visão do produto

Jarvis 3.0 = **cérebro + voz** de uma equipa de especialistas, base **nova e limpa**, otimizado para o dia a dia do Rodrigo (estudo, código, projetos, web, casa, memória).

Deve:

- Conversar ao nível Gemini app / Copilot  
- Delegar a Cursor, Hermes, OpenBot e tools locais  
- Continuar a falar enquanto jobs correm  
- Atualizar status (apps, pesquisas, automações)  
- Contexto estável após silêncio / reconnect / falha  
- Usar **Google AI Pro + ecossistema Google** + **containers**  
- UI/HUD alinhada ao uso real (não demo Mark LVI herdada)  

### Pilares

| Pilar | Significado |
| --- | --- |
| **Opção B** | Núcleo novo; portar o que vale do 2.0 |
| **Higiene** | Sem dead code, sem tools duplicadas, contratos claros |
| **Otimizar o forte** | Cursor / research / browser / desktop → excelentes, não “ok” |
| **Auditoria total** | Cada action, provider, UI: destino explícito |
| **Interface** | HUD de voz + jobs + projeto; settings só do que importa |
| **Contexto total** | Um assistente, mesma personalidade, sem buracos de silêncio |

---

## 2. O que já está bom no 2.0 (portar e melhorar)

### 2.1 Agente de código — forte no 2.0 via Cursor; destino Google no 3.0

No 2.0: CLI (`cursor_agent`), não UI do Cursor. Ask/plan/edit, confirmação de edit, freios anti-“já editei”, `project_context`. **Isto validou o comportamento** (orquestrar um coding agent por job, não clicar na IDE).

**Decisão de produto (Rodrigo, 2026-11-21):** preferência de destino = **ecossistema Google** — Antigravity / Gemini como especialista de código principal a médio prazo, para alinhar com AI Pro + Studio + Drive + Colab.

**Como desenhar (não “apagar Cursor amanhã”):**

| Camada | Papel |
| --- | --- |
| Contrato `code_agent` (núcleo) | Mesmo job: ask / plan / edit + status + cancel + confirm de edit |
| Backend **antigravity** / **gemini** | Preferido / default no 3.0 quando o adapter estiver estável (CLI, API ou headless fiável) |
| Backend **cursor** | Manter como adapter opcional / fallback — já provado; não é o “cérebro”, é uma mão |
| Hermes / OpenBot | Continuam equipas para build de apps; não confundir com o coding agent do repo local |

**P0:** Job Runtime + contrato `code_agent` + **um** backend que funcione (Cursor portado *ou* Antigravity se a Fase 2 provar caminho headless claro).  
**P1:** Default Google (Antigravity/Gemini); Cursor fica no YAML de equipas como opção.  
Não hardcodar “só Cursor” no cérebro — o 2.0 ensinou o *padrão*, não a marca eterna.

### 2.2 Research + browser — aceitável

`web_research` (search/research/news/price/fetch_page + cache) + `browser_control` (Playwright) + roteamento no prompt. Bom para produtos, jogos, preços.

**3.0:** grounding Gemini quando couber; browser em worker/container; pt-BR ao digitar.

### 2.3 Ganhos recentes (conversa Jarvis 2.0) — não reabrir sem motivo

| Área | Entrega |
| --- | --- |
| Orquestrador | Tools especializadas |
| Etapas A/C/D | web_research, cursor_agent CLI, roteamento browser/desktop |
| Desktop | `agent_desktop` por refs UIA |
| Sessão | SessionMemory + `[CONTEXT RESTORE]` (embrião) |
| Keep-alive | Sem ping Live mid-tool |
| Voz | pt-BR falado; “Estou pronto.” no mesmo dia |
| Qualidade | Debounce cursor; gates de confirmação |
| Pendente 2.0 | Jobs background + voz livre (**não fechado**) → **pilar do núcleo B** |

---

## 3. Dores (P0 de produto)

### 3.1 Silêncio

Tool longa bloqueia Live; mid-tool speak → reconnect; zero feedback.

**Req:** nunca silêncio morto sem estado falado ou HUD (“pesquisando…”, “job a correr…”, “reconectei…”).

### 3.2 Reconnect / amnésia

Não sabe o que falhou nem se já respondeu.

**Req:** session ledger durável + frase de retomada; `awaiting_speak` / `awaiting_user`.

### 3.3 Barge-in quebrado

No 2.0, barge-in por voz está **desligado** (echo). Continua a falar depois de “para”.

**Req:** corte imediato por comando + barge-in calibrado (headset vs speakers) + modos claros.

### 3.4 pt-BR na escrita

Fala ok; teclado/`set_value` sem acentos e com erros.

**Req:** pipeline de normalização pt-BR antes de clipboard/type; Unicode, não teclas ASCII.

---

## 4. Experiência desejada

### 4.1 Conversação

Estudo e brainstorm como Gemini/Copilot — não só “executar comando”.

### 4.2 Orquestração

| Situação | Alvo (configurável) |
| --- | --- |
| Construir app | Equipa Hermes (+ OpenBot) |
| Documentos | Bot/equipa docs |
| Casa | Bot home automation |
| Código/repo | `code_agent` → Antigravity/Gemini (preferido) / Cursor (fallback) |
| Web | research + browser |

Contrato comum: start / status / cancel / result.

### 4.3 Conversa + trabalho em paralelo

Confirma → delega → continua a falar → atualiza → anuncia resultado **uma vez**.

### 4.4 Google AI Pro = plataforma (usar de propósito)

**Princípio de produto (deixar explícito para o Carbon):** a conta **Google AI Pro** do Rodrigo não é “só a API key do Gemini”. É um **pacote de recursos** que o Jarvis 3.0 deve poder usar quando fizer sentido — AI Studio, Drive, Colab, modelos, grounding, e o que mais a conta desbloquear. O plano deve **abrir a porta** (adapters / jobs remotos), não obrigar a ligar tudo no P0.

Mapear o que a Pro inclui de facto vs. Workspace/Cloud à parte. Ativar por prioridade. **Possibilidade > implementação forçada.**

#### Pedido explícito do Rodrigo

| Recurso | Uso |
| --- | --- |
| Gemini API / Pro | Orquestração, passes baratos, além do Live |
| AI Studio | Prototipar prompts/tools/modelos |
| Drive | Memória longa, artefactos, research packs |
| **Google Colab** | Worker remoto opcional: notebooks / apps / jobs pontuais que não devem correr no PC da voz (GPU/CPU na cloud da conta) |
| Containers (local) | Workers no host: browser, docs, adapters, filas |

#### Google Colab — possibilidade aberta (recomendado no desenho)

Rodrigo quer **poder** usar Colab para correr uma aplicação ou job específico (treino leve, notebook de análise, protótipo, carga que pese no desktop), orquestrado pelo Jarvis.

| Ideia | Nota |
| --- | --- |
| Papel | Adapter `colab` (ou job type `remote_notebook`) no mesmo contrato start/status/cancel/result |
| Quando usar | Job pesado, experimental, ou “corre isto no Colab” por voz — **não** o path default de tudo |
| Como (a detalhar no plano) | Template de notebook no Drive → abrir/executar via fluxo Colab da conta; resultado volta (ficheiro no Drive / URL / resumo falado) |
| P0 | Só **contrato + placeholder** na arquitetura (“existe o slot”). Implementação quando houver 1–2 casos reais |
| Risco | Auth, timeouts, notebooks interativos vs headless — o Swarm marca trade-offs, não inventa magia |

**Opinião de produto:** faz sentido. Colab encaixa como **compute elástico da conta Pro**, a par de containers locais. Deixar a possibilidade no contrato de jobs já evita redesenhar depois; não precisa ser P0.

#### Catálogo a avaliar (resto do ecossistema)

| Recurso | Nota | Prioridade a validar |
| --- | --- | --- |
| Gemini Live | Núcleo voz | P0 |
| Grounding / Search | Factos sem browser | P0/P1 |
| Context cache / File API | Docs longos | P1 |
| NotebookLM | Estudo com PDFs | P1 |
| **Colab** | Apps/jobs remotos pontuais | **Slot P0 no desenho; build P1/P2** |
| Gmail | Mail por voz | P1/P2 |
| Calendar | Agenda | P1 |
| Docs / Sheets | Entregáveis / trackers | P1 |
| Tasks / Keep | Listas | P2 |
| Photos | Só opt-in | P2 / adiar |
| YouTube | Auditar actions 2.0 | Auditar |
| Home / Nest | Casa | P1 se for o stack |
| Chrome bookmarks | P2 | |
| Imagen | Assets | P2 |
| Veo | Só com caso claro | Adiar default |
| OAuth Google único | Scopes mínimos | P0 plataforma |
| Vertex / Cloud | Não assumir | Decisão aberta |

**Regras:** memória quente local; fria no Drive; segredos nunca em Drive aberto; workers = **containers locais e/ou Colab remoto**; OAuth opt-in por domínio; um conector Google bem feito > dez hacks; **todo recurso da conta Pro é candidato** — o roadmap decide quando.

---

## 5. Opção B — arquitetura alvo (decidida)

```text
┌─────────────────────────────────────────────────────────┐
│  NÚCLEO 3.0 (novo)                                      │
│  Voice host: Gemini Live + barge-in + HUD               │
│  Orchestrator: intents, Companion/Foreman               │
│  Job runtime: queue + status + cancel + nudge único   │
│  Session ledger: local quente + sync Drive              │
└────────────┬──────────────┬──────────────┬──────────────┘
             │              │              │
      Adapters portados   Equipas       Google connectors
      (do 2.0, limpos)    Hermes/       Drive, Calendar…
      cursor, research,   OpenBot…      (opt-in)
      browser, desktop
             │
      Workers: containers locais  +  Colab remoto (opcional, conta Pro)
```

### Princípios

1. Live nunca preso minutos dentro de tool longa.  
2. Proibido injectar fala Live com `tool_call` aberto.  
3. Progresso: HUD sempre; voz = pergunta ou tick seguro entre turnos.  
4. Paralelo ok; não dois edits no mesmo workspace sem fila.  
5. Cancel por voz chega ao worker.  
6. Pipeline pt-BR na escrita.  
7. Mesmo contrato de job para tools, equipas, **containers e Colab**.  
8. **Conta Google AI Pro = plataforma de recursos** (Gemini, Studio, Drive, Colab, …) — o 3.0 deve poder usá-los; não limitar mentalmente a “uma API”.  
9. Portar ≠ copiar: cada porto inclui melhoria listada na auditoria.  
10. UI nova mínima no núcleo — não arrastar `ui.py` monólito sem redesenho.  
11. Colab: **slot no desenho desde o plano**; implementação quando houver caso de uso concreto.

### Ordem de porto sugerida (ajustável na Fase 2)

1. Núcleo: voice loop + orchestrator + job queue + ledger (+ slot `code_agent` / `colab`)  
2. `project_context` + `code_agent` (backends: antigravity preferido quando viável; cursor fallback portado)  
3. `web_research` (+ grounding)  
4. `agent_desktop` + pipeline pt-BR  
5. `browser_control` → preferir container  
6. Google Drive sync memória  
7. Adapters Hermes / OpenBot  
8. Calendar / Gmail / Docs conforme mapa  
9. Home automation  
10. Resto só se a matriz disser “portar”

### O que nasce no núcleo (não “portar às cegas”)

- Session ledger (substitui SessionMemory frágil)  
- Job runtime (o gap do `planejamento_melhoria.md`)  
- Barge-in / modos de microfone  
- Narrator de status  
- HUD 3.0  
- Conector Google (OAuth + Drive base)  
- Registry de adapters/equipas  

---

## 6. Higiene + auditoria (inclui UI)

### Código

Inventário de `actions/`, `plugins/`, `providers/`, `openclaw/`, `core/`, `dashboard/`, `ui.py`.  
Fundir/matar duplicados (`web_search` vs `web_research`, OpenCLAW morto, etc.).  
Lazy load; fumo nas tools críticas; um conjunto de docs 3.0.

### Melhorar o que já funciona

| Peça 2.0 | Melhoria no porto |
| --- | --- |
| code_agent (ex-cursor) | Contrato estável; backend Google-first; status/cancel; multi-projeto |
| web_research | Desambiguação de termo ouvido; grounding; cache |
| browser_control | Container; flake↓; pt-BR; sessão persistente útil |
| agent_desktop | pt-BR; menos fallback cego; confirm só se destrutivo |
| SessionMemory | → ledger + Drive |
| prompt.txt | Enxuto; Companion/Foreman |

### UI

- O que o Rodrigo **olha** de verdade na voz?  
- HUD: estado, projeto, jobs, última falha/reconnect  
- Settings: mic, barge-in, Google, equipas  
- Avatar: manter / simplificar / opcional (trade-off CPU)  
- Dashboard web: só se remote/phone for real; senão adiar  

### Matriz (obrigatória na Fase 1)

`nome | uso real | portar+melhorar | fundir | matar | núcleo novo | container | notas`

---

## 7. Design notes (o plano deve concretizar)

### Session ledger

Eventos: `user_said`, `jarvis_spoke`, `job_*`, `disconnect`, `reconnect`.  
Campos `awaiting_speak` / `awaiting_user`. Retomada em uma frase.

### Barge-in

1. Comando local imediato (“para”, “chega”)  
2. EchoGuard calibrado  
3. Headset agressivo / speakers conservador + hotkey  

### Jobs

`start` → `status` → `cancel` → `result` (nudge único).

### pt-BR escrito

Gerar → normalizar → clipboard/Unicode.

### Modos

**Companion** (conversa/estudo) vs **Foreman** (orquestra) — mesmo cérebro, intent escolhe.

### Equipas (config)

```yaml
teams:
  build_app:
    primary: hermes_squad
    secondary: openbot_builder
    notify: voice+hud
  read_docs:
    primary: docs_bot
  home_automation:
    primary: home_bot
  code_repo:
    primary: code_agent
    backend: antigravity   # preferido; cursor = fallback
```

---

## 8. Entregáveis

### Fase 1

1. **`docs/JARVIS_3.0_AUDITORIA_2.0.md`** — inventário + matriz + riscos Live/Qt/threading + o que portar primeiro  

### Fase 2

2. **`docs/JARVIS_3.0_ARQUITETURA.md`** — núcleo B, contratos, adapters, Google, containers  
3. **`docs/JARVIS_3.0_ROADMAP.md`** — P0…Pn com aceite testável por voz  
4. **`docs/JARVIS_3.0_GAP_E_PORTO.md`** — mapa 2.0 → 3.0 (paths)  
5. **`docs/JARVIS_3.0_UI_E_UX.md`** — análise UI atual + proposta 3.0  
6. **`docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md`** — mapa Pro/ecossistema + host vs container **vs Colab** (slot remoto)  
7. **`docs/JARVIS_3.0_HIGIENE.md`** — o que morre/funde e ordem  
8. **`docs/JARVIS_3.0_DECISOES_ABERTAS.md`** — máx. 10 perguntas (avatar, Home stack, scopes Google, Hermes/OpenBot endpoints, viabilidade headless Antigravity…) — **sem** reabrir Opção A/B; coding default Google já preferido  
9. Opcional: **`docs/JARVIS_3.0_CONTRATO_EQUIPES.md`**

**Proibido na Fase 1–2:** rewrite do app, UI em código, multi-Live sem aprovação.

---

## 9. Critérios de aceite (norte)

- [ ] Job longo + conversa livre ao mesmo tempo  
- [ ] “Como vai?” / “terminou?” com estado real  
- [ ] Reconnect com retomada consciente  
- [ ] “Para” / barge-in eficaz (headset &lt; ~200 ms)  
- [ ] Texto digitado/colado em pt-BR com acentos  
- [ ] Cursor/research/browser ≥ 2.0 e melhores em status/latência  
- [ ] Equipas por config  
- [ ] Status no HUD + voz  
- [ ] Memória longa no Drive  
- [ ] ≥1 worker em container sem matar a voz  
- [ ] Arquitetura reserva **slot Colab / job remoto** na conta Pro (mesmo sem build no P0)  
- [ ] Plano trata AI Pro como **pacote de recursos**, não só chat API  
- [ ] Matriz de auditoria executada; UI justificada  
- [ ] Núcleo B identificável (não monólito Mark LVI renomeado)  

---

## 10. Tom

- pt-BR, direto, mecanismos &gt; buzzwords  
- Respeitar lições do 2.0  
- Opção B fechada; detalhar execução  
- Google: speculative vs confirmado na conta  
- Dúvidas de produto → A/B **locais** (ex.: avatar sim/não), nunca “voltar ao fork A”  

---

## 11. Mensagens prontas para colar

### 11.1 Fase 1 — Análise (Carbon; swarm opcional)

```text
Lê o ficheiro PLANEJAMENTO_JARVIS_3.0_ANTIGRAVITY_SWARM.md (fonte de verdade).

Fase 1 — só ANÁLISE do código em jarvis2.0/Mark-LVI-main/ (Jarvis_base só referência).
Opção B já está decidida (núcleo novo + portar).

Entrega: docs/JARVIS_3.0_AUDITORIA_2.0.md com:
- inventário de actions/plugins/providers/UI/core
- matriz: portar+melhorar | fundir | matar | núcleo novo | container
- riscos (Live reconnect, barge-in, Qt threads, silêncio mid-tool)
- top 10 ports na ordem certa para o núcleo B
- achados honestos sobre UI (o que parece demos vs útil)

Não escrevas o roadmap completo ainda. Não implementes código de produto.
```

### 11.2 Fase 2 — Plano (Carbon + Swarm)

```text
Auditoria Fase 1 APROVADA — ficheiro docs/JARVIS_3.0_AUDITORIA_2.0.md.
Ajustes do Rodrigo:
- Avatar: fora do P0 (opcional depois) — HUD mínimo sem 3D CPU.
- Dashboard phone: adiar P0.
- Coding agent: destino = ecossistema Google (Antigravity/Gemini como preferido).
  Não hardcodar só Cursor. Desenhar contrato code_agent com backends pluggáveis
  (antigravity/gemini preferido; cursor = fallback portado do 2.0).
  Na Fase 2: avaliar se Antigravity tem caminho headless/CLI/API fiável para o Jarvis
  orquestrar ask/plan/edit; se ainda não, P0 usa Cursor atrás do mesmo contrato e
  P1 troca o default para Google.
- Conta AI Pro = plataforma (Studio, Drive, Colab slot, etc.).

Segue PLANEJAMENTO_JARVIS_3.0_ANTIGRAVITY_SWARM.md — Fase 2 (Swarm se disponível).
Opção B travada. Gera todos os docs da secção 8 (referencia a auditoria; não a reescrevas).
Prioridade: silêncio/reconnect/ledger, barge-in, pt-BR escrita, jobs+voz livre,
code_agent (Google-first), research/browser melhorados, UI mínima, Google+Colab+containers,
Hermes/OpenBot.

Não implementes o app. Fecha com docs/JARVIS_3.0_DECISOES_ABERTAS.md (máx. 10).
```

### 11.3 Fase 3 — Build (só depois de aprovar o plano)

```text
Plano aprovado. Implementa apenas o P0 do docs/JARVIS_3.0_ROADMAP.md
no espírito Opção B (núcleo novo). Não portes o monólito inteiro.
Commits pequenos; pt-BR; sem secrets no git.
```

---

## 12. Sugestões extra (para o Rodrigo / Swarm)

1. **Skeleton do núcleo na Fase 2** — árvore de pastas proposta (`jarvis3/voice`, `orchestrator`, `jobs`, `adapters`, …) sem código.  
2. **Dia “golden path”** — 8 frases de teste por voz que o P0 tem de passar.  
3. **Headset como default de desenvolvimento** do barge-in; speakers = 2º perfil.  
4. **Confirmar stack de casa** (Google Home vs Home Assistant) antes do adapter.  
5. **Endpoints Hermes/OpenBot** numa página de config — senão o plano fica abstrato.  
6. **AI Studio** = laboratório de prompts versionado (export para o repo).  
7. **Não migrar dashboard phone** no P0 salvo uses todos os dias.  
8. **Telemetry local simples** (duração de job, reconnects/hora) para guiar P1.  
9. **Colab:** 1º caso candidato = job que o PC não deve aguentar (ex. análise pesada / protótipo GPU); Jarvis só orquestra e narra o resultado.  
10. **code_agent Google-first:** validar na Fase 2 se Antigravity expõe orquestração headless; senão Cursor no P0 atrás do mesmo contrato.  

---

*Brief pronto para Antigravity. Fluxo: Fase 1 (§11.1) → tu aprovas → Fase 2 Swarm (§11.2) → aprovas plano → Fase 3 build (§11.3).*
