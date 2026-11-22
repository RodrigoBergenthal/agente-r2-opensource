# Jarvis 3.0 — Prompt P1.1b: pasta dedicada no Drive

**Modelo:** Gemini Neon (swarm ok).  
**Depois de:** P1.1 OAuth+Drive já em código.  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`

---

## 0. Bloco pronto para colar

```text
MISSÃO (fatia pequena P1.1b): garantir pasta DEDICADA e inequívoca no Google Drive para o Jarvis 3.0, sem misturar com outros ficheiros do Rodrigo.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/. Sem secrets no git/Drive. Sem P1.2 Docker/Hermes. Sem commit a menos que eu peça.

CONTEXTO:
- P1.1 já tem jarvis3/google/drive.py + config/google.yaml com root_folder_name: "Jarvis3" e subpastas memory/research/plans/artifacts.
- Quero ZERO confusão no Meu Drive: tudo do Jarvis 3.0 sob UMA pasta raiz clara.

FAZ:
1) Renomeia/ajusta a pasta raiz para algo inequívoco, preferência:
   "Jarvis 3.0"  (ou "Jarvis3" se o espaço der problema na API — documenta a escolha).
2) Garante que no 1º upload (ou comando status/ensure) a pasta raiz + subpastas são criadas se não existirem (drive.file — só o que o app cria).
3) Opcional útil: tool/intent `drive_sync` command=`ensure_folders` (ou no `status`) que confirma/cria a árvore e devolve os nomes/ids em outcome (sem secrets).
4) Atualiza prompts (system_core / mode_foreman) para o Jarvis dizer por voz algo como: "Salvei em Drive → Jarvis 3.0 / research / …".
5) Testes offline: criação da pasta raiz + subpastas no mock; sanitize continua a bloquear .env/keys.
6) Atualiza docs/JARVIS_3.0_STATUS.md numa linha (P1.1b pasta dedicada).

NÃO FAZ:
- Calendar/Gmail/Docs
- Docker / browser_control
- Hermes/OpenBot
- Upload de qualquer secret

ACEITE:
- pytest verde na fatia
- Árvore: Jarvis 3.0/{memory,research,plans,artifacts}
- Voz após auth: "salva o resumo no Drive" → ficheiro só dentro dessa árvore
```

---

## 1. Como usar

1. Neon swarm · cola a **§0**.  
2. Anexa `jarvis3/config/google.yaml`, `jarvis3/google/drive.py`, `jarvis3/adapters/drive_sync.py`.  
3. Depois da auth: confirma no Drive que existe **Jarvis 3.0** (ou o nome escolhido) com as subpastas.
