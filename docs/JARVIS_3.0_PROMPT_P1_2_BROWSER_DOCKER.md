# Jarvis 3.0 — Prompt P1.2: `browser_control` + Docker local

**Modelo:** Gemini Neon (**swarm ok**).  
**Pré-requisito:** P0 Golden Path 8/8 + P1.1/P1.1b Drive ok.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (fatia P1.2): implementar browser_control isolado em Docker local atrás do Job Runtime do Jarvis 3.0.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/. jarvis2.0/ CONGELADO (ler como referência, NÃO editar).
Sem secrets no git/Drive. Sem commit a menos que eu peça.
Sem Hermes/OpenBot/Calendar/Gmail nesta fatia. Sem mexer em voz/barge-in defaults.

CONTEXTO:
- Decisão #3:A — Docker Desktop + WSL2 no P1 para isolar Playwright.
- Roadmap P1 #2 + aceite por voz: "abre o site X, preenche busca com 'análise de ação' e me lê o resultado" — Playwright no container, acentos ok, cancelável, sem matar latência da voz.
- Spec: docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md (Host vs Container), JARVIS_3.0_GAP_E_PORTO.md (browser_control), JARVIS_3.0_ARQUITETURA.md (contrato start/status/cancel/result).
- Referência legada (só leitura): jarvis2.0/Mark-LVI-main/actions/browser_control.py — portar ideias, NÃO copiar pyautogui/el.type(delay=50).
- teams.yaml já tem core_adapters.browser_control (container_rpc) — ligar de verdade.
- Pt-BR: usar fill()/clipboard Unicode do pipeline jarvis3/ptbr (não type char-a-char ASCII).

ENTREGÁVEIS:
1) Worker Playwright em container:
   - Dockerfile + docker-compose (ou equivalente) sob jarvis3/containers/browser/ (ou path claro).
   - Imagem com Chromium/Playwright; limites de RAM/CPU; profile isolado.
   - API interna HTTP/RPC mínima: start / status / cancel / result (JSON), alinhada a BaseAdapter.
2) Adapter jarvis3/adapters/browser_control/:
   - BaseAdapter async, resource_lock="browser_profile".
   - Intents mínimos P1.2: open_url | navigate, fill (texto pt-BR), click, extract_text/read, screenshot opcional.
   - Outcome.* + <<<UNTRUSTED source=browser>>> em payloads; cancelável via JobRuntime.
   - Se Docker indisponível: healthcheck degraded/unavailable com reason clara (não crashar o boot do Jarvis).
3) Tool Live declaration `browser_control` em prompts/loader.py + system_core/mode_foreman (quando usar vs web_research).
4) Wiring: app.py registry factory, router _TOOL_TO_TEAM, teams.yaml enabled com flags.
5) Testes offline:
   - Mock do RPC do container (sem Docker obrigatório no pytest CI).
   - fill pt-BR com acentos/ç.
   - cancel mid-job.
   - health quando docker down.
6) README curto em containers/browser: como subir Docker Desktop + compose up.
7) Atualizar docs/JARVIS_3.0_STATUS.md (P1.2).

ACEITE:
- pytest verde (suite jarvis3/tests; mocks sem Docker).
- Com Docker up: smoke manual documentado (open + fill "análise de ação" + read).
- Processo de voz (jarvis3.app) NÃO importa Playwright no processo principal.
- jarvis2.0/ intacto.

ORDEM DE TRABALHO (swarm ok):
(1) desenho contrato RPC + Dockerfile
(2) adapter + mocks/testes
(3) wiring Live/prompts
(4) docs/STATUS
Não declares P1 inteiro fechado — só P1.2.
```

---

## 1. Como o Rodrigo usa

1. Neon **swarm** · cola a **§0**.  
2. Anexa/aponta: `ROADMAP` P1, `GOOGLE_E_CONTAINERS`, `GAP_E_PORTO`, `teams.yaml`, `jarvis2.0/.../browser_control.py` (read-only).  
3. Garante Docker Desktop + WSL2 instalados antes do smoke real.
