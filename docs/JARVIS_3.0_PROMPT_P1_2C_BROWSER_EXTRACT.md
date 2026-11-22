# Jarvis 3.0 — Prompt P1.2c: browser extract + narração limpa

**Modelo:** Gemini Neon (**swarm ok**).  
**Pré-requisito:** P1.2b em código + smoke voz PASS com notas (2026-11-21).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (hotfix P1.2c): limpar narração em SELECTOR_NOT_FOUND e tornar extract/read de SERP (Bing) fiável na 1ª resposta de voz.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs/ STATUS). jarvis2.0/ CONGELADO. Sem commit a menos que eu peça.
Sem Hermes/Drive/Calendar/Gmail. Sem expandir P1.3.

EVIDÊNCIA DE CAMPO (P1.2b smoke voz ~21:23):
1) example.com + fill "análise de ação" → corretamente disse que não há busca; MAS também "Deu queued aqui na fila" — poluição. NÃO mencionar QUEUED/fila quando outcome é SELECTOR_NOT_FOUND / fail-fast ok.
2) Bing open+search "análise de ação" → 1ª vez: "não retornou texto da área principal" (extract flaky); 2ª (insistência): resultados reais (InfoMoney, modalmais, Suno). PASS só no retry.
3) DuckDuckGo → CAPTCHA/block + alternativas. PASS (sem inventar resultados).

CORRIGIR SÓ:
A) Narração/outcome: fill FAILED SELECTOR_NOT_FOUND → UMA mensagem clara ("página sem campo de busca"); zero menção a QUEUED/fila/aguardando.
B) Bing (e SERPs): após open_url com ?q= ou navegação de busca ok, extract_text/read deve mirar região estável de resultados (ou retry 1× com body/fallback) para a 1ª resposta de voz NÃO ser "sem texto da área principal" quando a página tem resultados.
C) NÃO regredir: cancel_all, fail-fast ~6s, CAPTCHA 418, Hermes, Drive.
D) Testes offline + STATUS linha P1.2c. pytest verde.
E) Sem commit unless asked.

ACEITE:
- example.com + fill → fail-fast + voz limpa (sem QUEUED).
- Bing ?q= / search → extract útil na 1ª leitura (smoke).
- DDG CAPTCHA continua honesto. Suite offline verde.
```

---

## 1. Smoke depois do patch

1. *"Abre example.com e preenche a busca com análise de ação"* → falha rápida; **sem** "queued"/"fila".  
2. *"Abre Bing, pesquisa análise de ação e lê o resultado"* → texto útil na **primeira** resposta.  
3. DuckDuckGo com block → CAPTCHA/alternativas, sem inventar hits.
