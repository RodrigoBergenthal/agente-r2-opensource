# Jarvis 3.0 — Prompt P1.2d: DDG CAPTCHA narration

**Modelo:** Gemini Neon (**swarm ok**; fatia miúda).  
**Pré-requisito:** P1.2c em código; smoke voz 2026-11-21 ~21:38 — Bing extract **PASS**; DDG narração **FAIL/odd**.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (hotfix P1.2d): corrigir narração de BROWSER_BLOCKED_CAPTCHA no DuckDuckGo — sem culpar o utilizador, sem recusar antes de tentar.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs/ STATUS). jarvis2.0/ CONGELADO. Sem commit a menos que eu peça.
Sem Hermes/Drive/Calendar/Gmail. Sem expandir SERP Bing extract (já PASS em P1.2c).

EVIDÊNCIA DE CAMPO (P1.2c smoke voz ~21:38):
1) Bing "Abriu o Bing com a busca análise de ação e leu os resultados" → PASS 1ª tentativa (definições, Wikipedia, links). GOAL P1.2c extract+nudge MET.
2) DDG "abre o DuckDuckGo com a busca análise de ação" → BAD UX: "Como você não vai tentar contornar, parei por aqui. Quer tentar buscar com a web_research ou de outra forma?"
   Esperado: TENTAR open DDG (ou ?q=); se 418/CAPTCHA → dizer claro "DuckDuckGo bloqueou (CAPTCHA/anti-bot), não consigo ler os resultados" + oferecer Bing ou web_research.
   NÃO: implicar que o utilizador recusou bypass / "você não vai contornar" / parar antes de tentar.

CAUSA PROVÁVEL (não inventar além disto):
- Outcome do adapter: "O site bloqueou o acesso com CAPTCHA; não vou tentar contornar." → Live rephraseia como culpa do user.
- mode_foreman / tool description não fixam a frase canónica nem proíbem "contornar"/"você não vai".

CORRIGIR SÓ (prompts + wording de outcome/nudge; sem bypass, sem inventar hits):
A) adapter CAPTCHA summary: remover "não vou tentar contornar". Preferir algo como "DuckDuckGo/o site bloqueou com CAPTCHA ou anti-bot; não consigo ler os resultados."
B) mode_foreman.md (+ tool description em loader.py se necessário): ao receber BROWSER_BLOCKED_CAPTCHA, SEMPRE: (1) ter tentado open_url/?q=/fill; (2) narrar bloqueio claro; (3) oferecer Bing (?q=) ou web_research; (4) NUNCA dizer que o user "não vai contornar" / recusou bypass; (5) NUNCA inventar resultados SERP.
C) NÃO regredir: cancel_all, fail-fast SELECTOR_NOT_FOUND, Bing SERP extract P1.2c, Hermes, Drive.
D) Teste offline mínimo se o summary string for assertado; pytest verde; STATUS + pointer.
E) Sem commit unless asked.

ACEITE:
- Pedido DDG → tenta abrir/buscar; se CAPTCHA/418 → frase honesta de bloqueio + oferta Bing/web_research; zero "você não vai contornar".
- Bing extract continua OK. Suite offline verde.
```

---

## 1. Smoke depois do patch

1. *"Abre o DuckDuckGo com a busca análise de ação"* → tenta; se block: *"DuckDuckGo bloqueou (CAPTCHA/anti-bot)…"* + Bing/`web_research`; **sem** culpa do user.  
2. Bing open+search+read → continua a devolver resultados reais (regressão P1.2c).  
3. `"para todas"` / cancel_all → intacto.
