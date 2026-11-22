# Jarvis 3.0 — Prompt P1.2b: hotfix browser_control (fila / timeout / cancel)

**Modelo:** Gemini Neon (**swarm ok**).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (hotfix P1.2b): corrigir browser_control após testes reais do Rodrigo — filas eternas, fill em site sem busca, cancel confuso, timeouts longos.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/. containers/browser + adapters/browser_control. Sem Hermes/Drive/Calendar. Sem commit a menos que eu peça.

EVIDÊNCIA DE CAMPO:
1) example.com + fill busca → timeout ~minutos (site NÃO tem input de busca). Jarvis falou "preenchendo" como se fosse lento.
2) duckduckgo.com → fill ficou QUEUED/RUNNING atrás do lock browser_profile enquanto jobs antigos (click/read/fill) ainda viviam; cancel às vezes matou o job ERRADO.
3) google.com/search?q=teste → CAPTCHA (ok reportar; não loop infinito).
4) "cancela todas" / "para todas" não limpou a fila de browser de forma fiável; Live inventou progresso enquanto jobs só estavam na fila.

CORRIGIR:
A) Fail-fast no worker (server.py):
   - fill: se seletor não existir em N segundos curtos (ex. 5–8s), FAILED com error_code=SELECTOR_NOT_FOUND (não esperar timeout gigante).
   - Timeout default fill/click bem menor (ex. 15–20s hard).
B) Adapter host:
   - Se open_url ok mas fill falha SELECTOR_NOT_FOUND → voice_summary clara: "esta página não tem campo de busca".
   - Não enfileirar click/read automaticamente se fill falhou (ou cancelar cadeia órfã).
   - job_cancel target=all (e "para todas" / "cancela todas") deve cancelar TODOS os jobs browser_control + RPC ativos no container.
C) Lock / fila browser_profile:
   - Ao cancelar all, libertar lock; não deixar QUEUED 180s+ fantasma.
   - Opcional: cancelar jobs browser anteriores do mesmo workspace ao receber novo open_url explícito (flag configurável, default on para P1).
D) Prompts Foreman:
   - Preferir sites com busca real (DuckDuckGo) OU URLs já com ?q=; example.com NÃO é alvo de fill.
   - Se URL já traz query (google.../search?q=), usar extract_text/read — NÃO inventar fill.
   - Nunca dizer "está preenchendo" se status=QUEUED; dizer "na fila" / "aguardando o navegador".
E) CAPTCHA: outcome failed recoverable com reason browser_blocked_captcha; não retentar em loop.
F) Testes offline + atualizar STATUS linha P1.2b.
G) pytest verde.

ACEITE:
- example.com + fill → falha <10s com mensagem clara.
- cancel all limpa fila browser.
- duckduckgo fill funciona com container healthy (smoke documentado).
- Narrator/status não mente QUEUED como "preenchendo".
```

---

## 1. Smoke depois do patch

1. `docker compose ... up -d` (já healthy).  
2. *"Abre example.com e preenche a busca com X"* → deve falhar rápido.  
3. *"Abre https://duckduckgo.com, preenche 'análise de ação' e lê o resultado."*  
4. Se encravar: *"cancela todas"* → fila zerada.
