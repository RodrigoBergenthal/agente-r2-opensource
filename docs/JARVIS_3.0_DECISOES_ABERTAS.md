# Jarvis 3.0 — Decisões Fechadas (Pronto para Fase 3 / Build P0)

**Data de fechamento:** 2026-11-21  
**Status:** **APROVADO E FECHADO** pelo Rodrigo Bergenthal. Todas as 8 decisões abertas foram respondidas e travadas para guiar a Fase 3 (Build P0) e as fases seguintes (P1/P2).  
**Referência:** [JARVIS_3.0_AUDITORIA_2.0.md](./JARVIS_3.0_AUDITORIA_2.0.md) e [JARVIS_3.0_ROADMAP.md](./JARVIS_3.0_ROADMAP.md).

> **Decisões estruturais prévias (travadas na Fase 1/2):** Opção B travada (núcleo novo + portar); Avatar 3D fora do P0 (HUD mínimo sem 3D CPU); `dashboard/` phone adiado no P0; `code_agent` Google-first (`antigravity` preferido, `cursor` fallback atrás do mesmo contrato); conta Google AI Pro como plataforma de recursos.

---

## Resumo Rápido das 8 Decisões Travadas

| # | Tema | Decisão Travada | Fase Impactada |
| :---: | --- | --- | :---: |
| **1** | `code_agent` (Antigravity SDK vs Cursor) | **A** — Smoke test rápido do `google-antigravity` SDK no dia 1 do P0; se houver bloqueio de auth/licença, P0 sobe em `cursor` atrás do mesmo contrato e P1 vira o default. | P0 / P1 |
| **2** | Perfis de áudio / Barge-in | **Perfis manuais `notebook/headset` ↔ `caixa de som`** — troca **somente** quando o Rodrigo pedir (por voz ou HUD), nunca automática. Default P0: `notebook/headset`. | P0 / P1 |
| **3** | Containers locais (Docker) | **A** — Instalar Docker Desktop + WSL2 no P1 para isolamento real de `browser_control` e workers. | P1 |
| **4** | Escopos OAuth Google iniciais | **A** — Começar no P1 só com **Google Drive** (`drive.file` / menor superfície); Workspace (Calendar/Gmail/Docs) entra de forma incremental depois. | P1 |
| **5** | Endpoints Hermes & OpenBot | **Ainda não ativos** — implementar adapter genérico HTTP/CLI + mock HTTP do contrato no P1 (validando com `docs_bot` local). | P1 |
| **6** | Lembretes (`reminder.py` vs Google) | **A** — Delegar 100% para **Google Calendar / Tasks** e aposentar `actions/reminder.py` (`schtasks`). | P1 |
| **7** | Automação da casa (`home_bot`) | **B — Home Assistant** (instância local/LAN via API REST/WebSocket). | P2 |
| **8** | 1º caso real de Google Colab | **B** — Manter slot `colab` (`remote_notebook`) reservado no contrato (P0/P1) e construir o adapter real no P2 quando surgir caso concreto. | P0 (slot) / P2 (build) |

---

## Detalhamento das Decisões

### 1. Auth do `google-antigravity` SDK na conta AI Pro vs arranque do P0 no Cursor
- **Decisão:** **A**
- **Regra de execução:** no início do P0, rodar 1 smoke test objetivo de instalação e auth do `google-antigravity` SDK na conta Google AI Pro. Passando limpo, `antigravity` já sobe como backend default do `code_agent` no P0; havendo atrito de auth/licença, o P0 sobe imediatamente com `cursor` (`agent.ps1` já instalado) atrás do mesmo contrato e o P1 conclui a virada para Google.

### 2. Perfis de áudio e microfone no P0 (Barge-in)
- **Decisão:** **Perfis manuais `notebook/headset` ↔ `caixa de som` (sem troca automática)**
- **Regra de execução:**
  - Dois perfis explícitos selecionáveis apenas sob pedido do Rodrigo (**por voz** — ex.: *"muda para caixa de som"* / *"muda para notebook"* — **ou pelo HUD**).
  - Nunca alternar perfil automaticamente por detecção de dispositivo para evitar comportamento imprevisível.
  - Default de arranque no P0: **`notebook/headset`** (foco em barge-in rápido `< ~200 ms` + corte imediato `"para"`).

### 3. Docker Desktop / WSL2 na máquina para containers locais
- **Decisão:** **A**
- **Regra de execução:** instalar/habilitar **Docker Desktop + WSL2** no P1 para rodar `browser_control` (Playwright) e workers pesados isolados atrás do contrato do Job Runtime.

### 4. Escopos OAuth Google iniciais no P1
- **Decisão:** **A**
- **Regra de execução:** iniciar o conector OAuth Google único no P1 apenas com escopo mínimo do **Google Drive** (memória fria e artefatos; zero segredos no Drive). Escopos de **Calendar/Tasks, Gmail e Docs** entram de forma incremental em seguida.

### 5. Endpoints e protocolo reais das equipas Hermes e OpenBot
- **Decisão:** **Ainda não ativos — adapter genérico + mock no P1**
- **Regra de execução:** implementar o adapter genérico HTTP/CLI seguindo [JARVIS_3.0_CONTRATO_EQUIPES.md](./JARVIS_3.0_CONTRATO_EQUIPES.md) e validar o P1 usando `docs_bot` local + servidor mock HTTP do contrato, pronto para plugar os endpoints reais de Hermes/OpenBot quando subirem.

### 6. Lembretes: `reminder.py` local (`schtasks`) vs Google Calendar/Tasks
- **Decisão:** **A**
- **Regra de execução:** aposentar `actions/reminder.py` (`schtasks` local) e centralizar 100% dos lembretes/agenda em **Google Calendar / Tasks** no P1.

### 7. Stack de automação da casa (`home_bot`)
- **Decisão:** **B — Home Assistant**
- **Regra de execução:** desenhar e implementar `home_bot` no P2 contra a API REST/WebSocket local do **Home Assistant** (com token armazenado em `.env`/keyring e confirmação por voz para ações sensíveis).

### 8. 1º caso de uso real para o slot Google Colab (`remote_notebook`)
- **Decisão:** **B**
- **Regra de execução:** manter o slot `colab` (`remote_notebook`) reservado no contrato do Job Runtime e no `config/teams.yaml` durante P0/P1, adiando a implementação do adapter real para o P2 quando houver uma carga GPU/pesada concreta.
