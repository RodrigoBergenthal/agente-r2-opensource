# Jarvis 3.0 — Prompt de REVISÃO P1.1 (OAuth + Drive)

**Papel:** Gemini (Neon ou outro) **revisa** a fatia já implementada. Cursor já fechou o código + testes.  
**Não implementar do zero.** Não abrir P1.2 (Docker/Hermes).

**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Status:** P1.1 em código · **297 passed** · Golden Path 8/8 aprovado.

---

## 0. Bloco pronto para colar (revisão)

```text
MISSÃO: REVISAR a fatia P1.1 (OAuth Google + Drive Sync) já implementada no Jarvis 3.0.
NÃO reescrevas do zero. NÃO inicies P1.2 Docker/Hermes/Calendar/Gmail.
Agente único focado (sem swarm).

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0

O QUE REVISAR:
- jarvis3/config/google.yaml
- jarvis3/google/{paths,config,sanitize,oauth,drive,__init__}.py
- jarvis3/adapters/drive_sync.py
- Wiring: app.py, orchestrator/router.py, config/prompts/loader.py, teams.yaml, system_core.md, mode_foreman.md
- Testes: jarvis3/tests/test_drive_sync_p11.py (+ impacto em test_p06_prompts_telemetry / test_p06_app_bootstrap)
- Spec: docs/JARVIS_3.0_GOOGLE_E_CONTAINERS.md §2 · DECISOES #4:A · ROADMAP P1 #3 · STATUS

CHECKLIST DE REVISÃO:
1) Escopo OAuth = só drive.file?
2) Secrets só em %LOCALAPPDATA%\Jarvis3\secrets\ (nunca git, nunca Drive)?
3) sanitize bloqueia .env / API keys / tokens / JWT-like?
4) Tool drive_sync: save_text + status; outcome + UNTRUSTED; cancelável?
5) Boot sem oauth_client.json não crasha (health degraded)?
6) Testes cobrem block de secret + upload limpo offline?
7) Gaps de segurança, higiene ou regressão P0 (voz/confirm/desktop)?

SAÍDA:
- Veredito: APROVAR / APROVAR COM RESSALVAS / CORRIGIR (lista curta de patches).
- Se CORRIGIR: patches mínimos + testes; senão só relatório.
- Não declares P1 inteiro fechado — só P1.1.
```

---

## 1. Como o Rodrigo usa

1. Chat Gemini · cola a **§0**.  
2. Anexa (ou aponta) os ficheiros da lista acima + este `.md`.  
3. Auth real (fora da revisão): colocar `oauth_client.json` em `%LOCALAPPDATA%\Jarvis3\secrets\`, autorizar, voz: *"Salva o resumo dessa pesquisa no meu Drive."*

---

*Review prompt — P1.1 já implementada no Cursor — 2026-11-21.*
