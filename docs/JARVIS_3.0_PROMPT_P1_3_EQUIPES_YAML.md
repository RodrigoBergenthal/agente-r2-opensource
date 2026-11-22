# Jarvis 3.0 — Prompt P1.3: Equipas YAML (HTTP genérico + docs_bot mock)

**Modelo:** Gemini Neon (**swarm ok**).  
**Independente de Docker** — pode correr em paralelo com a instalação do Docker Desktop.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (fatia P1.3): plugar equipas externas por YAML no Jarvis 3.0 — adapter HTTP/CLI genérico + mock + docs_bot local. Hermes/OpenBot endpoints reais AINDA NÃO existem (Decisão #5).

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/. jarvis2.0/ congelado (só leitura se preciso).
Sem secrets no git. Sem commit a menos que eu peça.
NÃO Docker/browser nesta fatia. NÃO Calendar/Gmail. NÃO mexer em barge-in defaults.

CONTEXTO:
- Spec obrigatória: docs/JARVIS_3.0_CONTRATO_EQUIPES.md (BaseAdapter start/status/cancel/result/healthcheck, Outcome, <<<UNTRUSTED>>>, teams.yaml).
- Decisão #5: endpoints Hermes/OpenBot ainda não ativos → implementar adapter genérico HTTP + servidor mock do contrato; validar com docs_bot local; deixar teams.yaml pronto para plugar URLs reais depois via ${ENV}.
- teams.yaml já declara build_app (hermes_squad / openbot_builder) e read_docs (docs_bot) — ligar de verdade.
- Aceite P1 por voz (quando mock up): "manda o Hermes criar o protótipo X" / "pede pro docs_bot resumir a especificação Y" → job no HUD, "como vai?", anúncio único ao done.

ENTREGÁVEIS:
1) jarvis3/adapters/http_team/ (ou nome claro):
   - HttpTeamAdapter(BaseAdapter): POST start, GET status, POST cancel, GET result contra base_url do YAML.
   - Timeouts, cancel_grace, headers Authorization via ${ENV} (nunca hardcoded).
   - Payload externo sempre wrap_untrusted("team"|team_name, ...).
   - healthcheck: ping /health → healthy/degraded/unavailable; failover primary→secondary no Registry já existente.
2) Mock HTTP do contrato (stdlib ou fixture):
   - jarvis3/containers/team_mock/ OU servidor em-processo só para testes + script opcional.
   - Simula hermes_squad / openbot_builder / docs_bot com jobs async curtos.
3) docs_bot local mínimo (pode ser o mock com intent summarize/read):
   - Aceita prompt + path/texto; devolve resumo em voice_summary + payload UNTRUSTED.
4) Wiring:
   - factories em app.py para hermes_squad, openbot_builder, docs_bot (ou um factory parametrizado por team cfg).
   - Tools Live: pelo menos `dispatch_team` OU tools `hermes_squad` / `docs_bot` / `openbot_builder` em loader.py + prompts Foreman.
   - router _TOOL_TO_TEAM aliases.
5) config/endpoints.yaml (ou secção em teams.yaml) com:
   hermes_squad.base_url: ${HERMES_BASE_URL:-http://127.0.0.1:8780}
   openbot_builder.base_url: ${OPENBOT_BASE_URL:-http://127.0.0.1:8781}
   docs_bot.base_url: ${DOCS_BOT_BASE_URL:-http://127.0.0.1:8782}
   enabled flags; risk_level; timeout_s.
6) Testes offline (sem rede real):
   - mock transport: start <200ms, progress, done, cancel, UNTRUSTED, failover quando primary unhealthy.
   - docs_bot summarize happy path.
7) README curto: como subir mock e apontar ENV.
8) Atualizar docs/JARVIS_3.0_STATUS.md (P1.3).

ACEITE:
- pytest verde na suite (mocks).
- Boot Jarvis sem endpoints reais → health degraded, sem crash.
- Com mock up: voz/tool dispara job da equipa, HUD mostra team name, cancel funciona.
- jarvis2.0/ intacto.

ORDEM (swarm ok):
(1) contrato HTTP + mock
(2) HttpTeamAdapter + docs_bot
(3) YAML/wiring/prompts
(4) testes + STATUS
Não declares P1 inteiro fechado — só P1.3.
```

---

## 1. Como usar

1. Neon **swarm** · cola a **§0**.  
2. Anexa: `CONTRATO_EQUIPES.md`, `teams.yaml`, `DECISOES` #5, `STATUS`.  
3. Docker pode continuar a instalar em paralelo — esta fatia não precisa dele.
