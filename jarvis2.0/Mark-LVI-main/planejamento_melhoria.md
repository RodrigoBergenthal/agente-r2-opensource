# Planejamento — melhorias Jarvis 2.0

Data: 2026-11-14  
**Único ficheiro de plano vivo** deste projeto. Não criar outros `PLANO-*` / `planejamento_*`.

---

## Feito (fase anterior — resumo)

Orquestrador por tools (`web_research`, `browser_control`, `cursor_agent`, `agent_desktop`); keep-alive sem ping Live; ask mais rápido (`composer-2.5-fast`, ~15→8 s); confirmação por voz no edit; freios anti-“já editei”; pesquisa web que esgota fontes e pede confirmação do termo; “Estou pronto.” no restart no mesmo dia. Sem multi-agente paralelo.

---

## Próximo passo — jobs em background + voz livre

**Problema:** enquanto `cursor_agent` (ou outra tool longa) corre, o Live fica preso no `tool_call` e o utilizador ouve silêncio. Não queremos `send_client_content` a meio do tool (já causou reconnect).

**Objetivo:** o orquestrador de voz continua a responder (“como vai?”, “cancela”, até outra tarefa) enquanto o trabalho pesado corre noutro sítio.

### Arquitetura alvo

```text
Voz (Gemini Live)  ←→  Orquestrador (sempre “livre” para falar)
                           │
                           ├─ Job queue (thread/processo)
                           │     cursor_agent / web_research / …
                           │
                           └─ Job state na SessionMemory
                                 running | progress | done | failed
```

| Peça | Papel |
| --- | --- |
| Live | Só conversa e decide; **não** bloqueia minutos dentro de `_execute_tool` para jobs longos |
| Worker | Executa o CLI/agente fora do turno Live |
| Estado | `job_id`, tool, pedido, status, últimos eventos — para “terminou?” / “como vai?” |
| Narrador | Responde a partir do estado; progresso por log + respostas a pedido (ou tick **só** quando não há tool Live pendente) |

### Regras

1. **Proibido** injetar fala Live (`plugin_say` / `send_client_content`) enquanto um `tool_call` Live ainda está aberto.
2. Progresso no HUD/log sempre; voz de progresso = o utilizador pergunta, ou tick seguro entre turnos.
3. Paralelo: ok job código + pesquisa web; **evitar** dois `cursor_agent` no mesmo workspace ao mesmo tempo (conflito de ficheiros).
4. Cancel: comando de voz → marca job `cancel` → worker para quando puder.
5. Ao terminar: nudge `[SPEAK TOOL RESULT]` como hoje (resultado real, sem inventar “editei”).

### Ordem de implementação

1. Fila + estado (`running` / `done` / `failed`) + “como vai?” / “terminou?” a ler o estado  
2. `cursor_agent` (e depois `web_research`) a correr em background; Live devolve “comecei…” e fica livre  
3. Opcional: 2º job em paralelo com regras de conflito  
4. Só depois: ticks de voz periódicos (se a métrica ainda mostrar silêncio a mais)

### Fora de escopo neste passo

- Segundo Gemini Live / multi-cérebro no mesmo canal  
- `browser_agent` separado (continua `browser_control`)  
- Trocar o motor de voz por performance  

---

## Aceite (quando este passo estiver feito)

- [ ] Pedir um edit longo → Jarvis diz que começou e **continua a responder** a perguntas curtas  
- [ ] “Como vai o trabalho?” → resposta a partir do estado do job, sem inventar  
- [ ] Job termina → fala o resultado uma vez (nudge)  
- [ ] Sem reconnect causado por ping mid-tool  
- [ ] Dois `cursor_agent` no mesmo repo bloqueados ou em fila, não em paralelo cego  

---

## Histórico de planos apagados

Consolidados antes nesta linha: `planejamento_unificado.md`, `planeamento.md`, `planejamento_de_melhorias.md`, `docs/PLANO-CONTEXTO-CURTO.md`, `docs/PLANO-KEEPALIVE-MAIN.md`, `docs/PLANO-ORQUESTRADOR-AGENTES.md`.

`docs/PLANO-LAST-AGENT.md` é **artefacto runtime** do `cursor_agent` mode=plan — não é plano de produto.
