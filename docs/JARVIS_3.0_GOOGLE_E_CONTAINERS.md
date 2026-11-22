# Jarvis 3.0 — Plataforma Google AI Pro, `code_agent`, Containers e Slot Colab

**Data:** 2026-11-21  
**Base arquitetural:** Opção B travada (núcleo 3.0 novo + portar e melhorar peças selecionadas do 2.0).  
**Referência obrigatória:** [JARVIS_3.0_AUDITORIA_2.0.md](JARVIS_3.0_AUDITORIA_2.0.md) (especialmente §3, §5 e §7).  
**Escopo deste documento:** Especificar o uso real da conta **Google AI Pro** como plataforma de recursos, o modelo de OAuth único, a estratégia Google-first para `code_agent`, a matriz de isolamento (**Host Windows vs Container Local vs Colab Remoto**) e o desenho do slot `colab`.

---

## 1. Google AI Pro como Plataforma de Recursos

A conta **Google AI Pro** do Rodrigo não deve ser tratada apenas como uma `GEMINI_API_KEY` para o canal de voz. Ela organiza um ecossistema de capacidades plugáveis atrás de `jarvis3/google/`.

Para evitar acoplamento prematuro ou premissas falsas sobre faturamento/entitlements, a tabela abaixo separa estritamente o que está **Confirmado / já provado** do que é **Especulativo / a validar na conta** (diferenciando o que vem incluído na assinatura Pro do consumidor vs o que exige Google Cloud/Workspace faturado à parte).

### 1.1 Mapa de Capacidades Google (Confirmado vs A Validar)

| Recurso Google | Classificação | Papel no Jarvis 3.0 | Fase alvo | Observação técnica / fronteira de conta |
| --- | --- | --- | :---: | --- |
| **Gemini Live** (`google-genai`) | **Confirmado / já provado** | Canal principal de voz bidirecional no `Voice Host`. | **P0** | Já em produção no 2.0 (`core/gemini.py`). Validar limites de RPM/TPM da chave vinculada à conta Pro vs tier gratuito/pago da API AI Studio. |
| **Gemini Pro / Flash (passes rápidos)** | **Confirmado / já provado** | Passes curtos fora do canal de voz: normalização/revisão pt-BR, resumo de saída de jobs, síntese de pesquisa e reconstrução de contexto pós-reconnect. | **P0** | Já usado em one-shot no 2.0 (`core/gemini.py`). Rodar com timeout estrito e cooldown de quota. |
| **Google Search Grounding** | **Confirmado / já provado** | Respostas factuais, cotações, clima e notícias sem abrir browser (dentro do `web_research` fundido). | **P0** | Já ativo no 2.0 (`actions/web_search.py`, `_gemini_search`). Substitui `weather_report.py` quebrado. |
| **Google AI Studio** | **Confirmado / já provado** | Laboratório versionado para prototipar prompts (`Companion` / `Foreman`), testar schemas de tools e exportar artefatos de texto para o repo. | **P0** | Ferramenta de engenharia offline; **zero acoplamento no runtime** do Jarvis. |
| **Google Drive** | **Confirmado (API padrão) / requer OAuth** | Memória fria (snapshots da memória longa), armazenamento de artefatos (research packs, planos, logs exportados) e ponte de arquivos para o slot `colab`. | **P1** | **Regra absoluta: nunca enviar segredos (`.env`, API keys, tokens OAuth, credenciais) para o Drive.** |
| **File API & Context Cache (Gemini)** | **A validar na conta / API tier** | Ingestão de PDFs, áudios, vídeos e repositórios grandes no `file_processor` sem estourar o prompt local. | **P1–P2** | Disponível na Gemini Developer API; validar limites de retenção (48 h na File API) e se Context Cache exige billing ativo no AI Studio. |
| **Google Colab** | **Confirmado na assinatura Pro / automação headless a validar** | Worker remoto opcional (`adapter: colab`, `job_type: remote_notebook`) para cargas GPU/pesadas fora do PC da voz. | **P0 (só slot) / P2 (build)** | Assinatura Pro dá compute/GPU em sessões Colab, mas automação headless confiável exige desenho específico (ver §4.3). |
| **Gmail** | **A validar (OAuth consumidor + escopo restrito)** | Leitura resumida sob demanda e rascunho de e-mails com confirmação explícita antes de envio. | **P1 (opt-in)** | Scopes `gmail.readonly` / `gmail.compose` exigem app OAuth em modo *Testing* (usuário de teste = própria conta do Rodrigo) para não precisar de verificação pública Google. |
| **Google Calendar** | **A validar (OAuth consumidor)** | Consulta de agenda, criação de eventos e possível substituição de `actions/reminder.py` (`schtasks`). | **P1 (opt-in)** | API gratuita dentro de quotas pessoais; confirmar na Fase 2 se absorve `reminder.py`. |
| **Google Docs / Sheets** | **A validar (OAuth consumidor)** | Exportar research packs, planos de arquitetura ou planilhas estruturadas direto no Drive. | **P1–P2 (opt-in)** | Usa o mesmo fluxo OAuth de Drive + scopes `documents` / `spreadsheets` sob demanda. |
| **Google Tasks / Keep** | **A validar (Keep restrito)** | Lembretes rápidos e listas de tarefas por voz. | **P1–P2 (opt-in)** | **Atenção:** Google Tasks tem API pública padrão; **Google Keep API oficial é restrita a Google Workspace Enterprise** (não assumir Keep em conta pessoal). |
| **Google Photos** | **Especulativo / opt-in restrito** | Busca/organização de fotos sob comando explícito. | **P2+ (opt-in)** | Google restringiu a Photos Library API em 2025 (foco em Picker API interativa). Não planejar automação silenciosa sem validar escopos atuais. |
| **NotebookLM** | **Especulativo / sem API pública geral** | Síntese profunda de coleções de fontes/estudos. | **P2 (se houver API/bridge)** | NotebookLM consumidor não expõe API programática aberta estável (Enterprise fica em Google Cloud). Tratar como integração manual via export Drive até existir API oficial. |
| **Google Home / Nest** | **Especulativo / a validar stack da casa** | Controle de dispositivos domésticos (`home_bot`). | **P2** | Google Smart Device Management (SDM) exige registro/taxa de desenvolvedor e tem cobertura limitada por marca. Validar em `DECISOES_ABERTAS.md` se a casa usa Google Home ou **Home Assistant** (mais aberto para automação local). |
| **Imagen** | **A validar na conta / API tier** | Geração pontual de imagens/diagramas visuais sob pedido. | **P2 (opt-in)** | Validar disponibilidade na chave Gemini Developer API vs exigência de Vertex AI. |
| **Veo** | **Especulativo — adiar** | Geração de vídeo. | **Adiado (fora P0–P2)** | Custo/latência altos e sem caso de uso no fluxo de voz atual. |
| **Vertex AI / Google Cloud pago** | **Não assumir** | Compute gerenciado, Cloud Run, endpoints corporativos. | **Fora do escopo** | Não está incluído na assinatura Google AI Pro do consumidor. Só considerar se o Rodrigo aprovar billing explícito em GCP. |

---

## 2. Arquitetura de OAuth Google Único e Separação de Segredos

No Jarvis 2.0 (`memory/config_manager.py`), `config/api_keys.json` misturava chaves secretas com preferências de UI, áudio e providers (Auditoria §2.4 e §3). No Jarvis 3.0, **segredos e configuração são estritamente separados**, e todos os conectores Google compartilham um único módulo `jarvis3/google/auth.py`.

### 2.1 Separação estrita de segredos vs configuração

| Camada | Localização | Conteúdo | Versionado no Git? | Vai para o Drive? |
| --- | --- | --- | :---: | :---: |
| **Configuração declarativa** | `jarvis3/config/*.yaml` (`app.yaml`, `teams.yaml`, `audio.yaml`, `google.yaml`) | Perfis de barge-in, lista de equipas, scopes Google habilitados, timeouts, flags de features. | **Sim** | Opcional (backup) |
| **Segredos de API** | `.env` local (ou Windows Credential Manager via `keyring`) | `GEMINI_API_KEY`, tokens de adapters externos (Hermes/OpenBot). | **Nunca** (`.gitignore`) | **Nunca** |
| **Credenciais OAuth Google** | `%LOCALAPPDATA%\Jarvis3\secrets\` (`oauth_client.json` + `token_store` criptografado / `keyring`) | Client ID/Secret do app desktop pessoal + refresh token OAuth 2.0. | **Nunca** | **Nunca** |
| **Memória fria & artefatos** | `Google Drive / Jarvis3/` | Snapshots sanitizados de `long_term.json`, research packs, planos markdown, inputs/outputs do Colab. | Não | **Sim** |

### 2.2 OAuth 2.0 único com scopes mínimos (opt-in incremental)

- **Um único app OAuth Desktop** criado pelo Rodrigo no Google Cloud Console (sem billing obrigatório) em modo *Testing* com a própria conta Google AI Pro na lista de test users.
- **Fluxo local padrão:** `InstalledAppFlow` (loopback `127.0.0.1:<porta_ephemeral>`), abrindo o navegador apenas na primeira autorização ou ao habilitar um novo domínio.
- **Autorização incremental (`include_granted_scopes=true`):** o usuário só concede escopo quando ativa o conector em `config/google.yaml`:
  - **Nível 0 (P0):** Zero OAuth obrigatório — apenas `GEMINI_API_KEY` para Live, Flash/Pro e Grounding.
  - **Nível 1 (P1 base):** `https://www.googleapis.com/auth/drive.file` — **acesso estrito apenas aos arquivos/pastas criados pelo próprio Jarvis** (não concede leitura de todo o Drive pessoal).
  - **Nível 2 (P1 opt-in produtividade):**
    - Calendar: `calendar.events` (ou `calendar.readonly` se o usuário quiser só consulta).
    - Tasks: `tasks`.
    - Gmail: `gmail.readonly` + `gmail.compose` (envio real exige confirmação por voz/botão HUD; evitar `mail.google.com` full access).
    - Docs/Sheets: cobertos por `drive.file` para arquivos gerados pelo Jarvis.
- **Revogação e higiene:** comando local `jarvis google status` / `jarvis google revoke` e filtro de sanitização antes de qualquer upload ao Drive (bloqueia padrões de chaves `AIza...`, `sk-...`, tokens JWT, arquivos `.env`).

---

## 3. Avaliação Técnica `code_agent` Google-First

Decisão travada pelo Rodrigo: o especialista de código (`code_agent`) deve ser **Google-first**, com o ecossistema **Antigravity** como backend preferido e o **Cursor CLI** (validado no 2.0) como fallback atrás do **mesmo contrato de Job Runtime**.

### 3.1 Estado factual verificado na máquina Windows atual

- **Presente no sistema:** Cursor CLI em `C:\Users\Rodrigo Bergenthal\AppData\Local\cursor-agent\agent.ps1` (já validado diariamente no 2.0 via `actions/cursor_agent.py`).
- **Ausentes do PATH atual:** `agy` (Antigravity CLI), `gemini` e `docker`.
- **Disponível oficialmente no ecossistema Antigravity:**
  - **Antigravity Python SDK** (`pip install google-antigravity`): expõe `google.antigravity.Agent`, `LocalAgentConfig` e `CapabilitiesConfig` em `asyncio` nativo.
  - **Antigravity CLI** (`agy`): CLI interativa/headless com configuração em `~/.gemini/antigravity-cli/settings.json`.

### 3.2 Comparativo técnico factual

| Critério | Antigravity Python SDK (`google-antigravity`) | Antigravity CLI (`agy`) | Cursor CLI (`agent.cmd` / `agent.ps1`) |
| --- | --- | --- | --- |
| **Interface de integração** | Nativa Python `asyncio` (`google.antigravity.Agent`, `LocalAgentConfig`). Sem parsing frágil de stdout/cmd. | Subprocesso CLI (`agy ...`), configuração em `~/.gemini/antigravity-cli/settings.json`. | Subprocesso PowerShell/CMD (`agent -p`), exige sanitização de `\n\n` no `agent.cmd` (bug conhecido do 2.0). |
| **Segurança `ask`/`plan` vs `edit`** | **Read-only por padrão** (`ask`/`plan` sem escrita). Escrita/execução só com `CapabilitiesConfig()` explícito (`edit_file`, `run_command`). | Flags/permissões via CLI e `settings.json`. | Depende de flag `--mode` / prompt; no 2.0 precisou de regex de detecção de falso edit (`_FALSE_EDIT_CLAIM`). |
| **Streaming de progresso e cancelamento** | **Nativo:** stream assíncrono de `response`, `response.thoughts` e `response.tool_calls`; cancelamento via `asyncio.Task.cancel()`. | Stdout streaming de subprocesso; cancelamento via kill de processo. | No 2.0 era `subprocess.run()` bloqueante; no 3.0 exige port para `Popen` assíncrono + `terminate()`/`kill()` da árvore de processos. |
| **Recuperação de plano longo** | Direta do stream estruturado (sem raspar disco). | Captura de stdout/arquivo. | No 2.0 exigia fallback em `docs/PLANO-LAST-AGENT.md` e `~/.cursor/projects/**/agent-transcripts/*.jsonl`. |
| **Alinhamento com conta Google AI Pro** | **Alto (Google-first)** — mas exige smoke test de autenticação/quota na máquina antes de virar default. | **Alto (Google-first)** — mesma validação de auth e instalação no PATH. | Independente (assinatura/conta Cursor separada). |
| **Prontidão hoje na máquina** | Precisa `pip install google-antigravity` + validação de auth. | Não instalado no PATH. | **Já instalado e validado no 2.0.** |

**Escolha técnica dentro do ecossistema Google:** preferir o **Antigravity Python SDK (`google-antigravity`)** em vez de embrulhar `agy` por subprocesso. O SDK elimina fragilidade de shell Windows (`cmd.exe`/PowerShell escaping), garante isolamento read-only nativo para `ask`/`plan` e alimenta diretamente os eventos de progresso (`thoughts`, `tool_calls`) do Job Runtime e do HUD 3.0. O `agy` fica apenas como alternativa operacional caso o SDK apresente restrição de ambiente.

### 3.3 Risco de auth/licença e Plano de Transição P0 → P1

- **Risco real:** o acesso programático do `google-antigravity` SDK pode exigir login específico, entitlement separado ou limite de quota diferente da assinatura Google AI Pro web.
- **Mitigação sem retrabalho (contrato único):**
  1. O Job Runtime e o Orchestrator só conhecem o contrato `code_agent` (`backend: antigravity | cursor`, `mode: ask | plan | edit`, `workspace`, `start/status/cancel/result`, lock exclusivo por workspace em `edit`).
  2. **Smoke test no início do P0 (15–30 min):** instalar `google-antigravity` no venv do `jarvis3`, rodar 1 teste `ask` read-only + 1 teste `edit` com `CapabilitiesConfig()` em repo de teste e medir latência/auth.
  3. **Rota A (auth OK no P0):** `antigravity` nasce como backend default já no P0; `cursor` permanece plugado como fallback imediato em `config/teams.yaml` (troca por config ou por voz em caso de quota/erro).
  4. **Rota B (atrito de auth/setup no P0):** P0 sobe estável com `cursor` (já assíncrono e cancelável) atrás do mesmo contrato `code_agent`, sem atrasar a entrega do Núcleo B; no **P1**, assim que a auth/entitlement estiver resolvida, troca-se apenas `default_backend: antigravity` em `config/teams.yaml` — **zero mudança** no Voice Host, Orchestrator, Ledger ou HUD.

---

## 4. Matriz de Execução: Host Windows vs Container Local vs Colab Remoto

O processo da voz (`Voice Host` + `Orchestrator` + `HUD 3.0`) precisa de latência previsível (< 200 ms no barge-in) e acesso direto a áudio/UIA no Windows. Tudo que consome RAM imprevisível, manipula conteúdo externo não confiável ou roda cargas pesadas deve ser isolado.

### 4.1 Critérios objetivos de posicionamento

| Camada de Execução | Quando usar (critérios objetivos) | Exemplos concretos no Jarvis 3.0 | O que **não** colocar aqui |
| --- | --- | --- | --- |
| **Host Windows (processo nativo)** | Precisa de acesso direto a áudio Windows (WASAPI/mic/speakers), janela ativa/UIA, clipboard pt-BR, filesystem local de repos ou latência < 200 ms. | `Voice Host` (Gemini Live + barge-in), `HUD 3.0`, `Job Runtime` + `Ledger`, `project_context`, `code_agent` (`antigravity`/`cursor`), `agent_desktop`, `open_app`, `file_controller`, `computer_settings` (OS), `screen_processor`, `web_research` leve. | Playwright/Chromium persistente, `ffmpeg`/OCR pesado, código experimental de terceiros. |
| **Container Local (Docker / WSL2)** | Precisa isolar dependências pesadas, evitar vazamento de memória/processos no host da voz, aplicar limites de CPU/RAM (`--memory`, `--cpus`) ou rodar parsers/adapters externos potencialmente instáveis ou não confiáveis. | **`browser_control` (Playwright)** (P1), **`file_processor` pesado** (`ffmpeg`, OCR/Tesseract, conversão de mídia), adapters externos isolados (ex.: bridges HTTP de equipas ou `dashboard/` remoto se reativado no P2). | Captura de microfone/playback, controle UIA de janelas Windows (`agent_desktop`), edição direta de repos locais sem necessidade (evita overhead de I/O Windows↔WSL2). |
| **Colab Remoto (`remote_notebook`)** | Precisa de **GPU**, RAM alta fora do PC, bibliotecas pesadas de ML/dados ou execução batch assíncrona que não justifica manter container pesado local, e tolera latência de bootstrap (segundos a minutos). | Treino/fine-tuning leve, transcrição/análise pesada em lote, processamento de datasets/PDFs volumosos, notebooks experimentais sob pedido explícito ("roda isso no Colab"). | Qualquer tarefa interativa rápida (< 30 s), acesso a arquivos locais privados sem cópia sanitizada, segredos/credenciais, ações no desktop Windows. |

### 4.2 Pré-requisitos para Containers Locais na máquina Windows

- **Estado atual verificado:** `docker` **não está no PATH** desta máquina.
- **Pré-requisitos para habilitar P1 (`browser_control` e workers em container):**
  1. **WSL2** habilitado no Windows (`wsl --status` / kernel atualizado).
  2. **Docker Desktop** (ou alternativa compatível com Docker Engine CLI, ex.: Rancher Desktop / Podman com docker-compat) instalado e acessível no PATH.
  3. **Política de rede e volume dos containers do Jarvis:**
     - Container expõe apenas API HTTP/JSON local em `127.0.0.1:<porta>` (nunca `0.0.0.0`) ou comunicação via stdin/stdout gerenciada pelo `Job Runtime`.
     - Montagem de volume estritamente restrita a pasta de trabalho efêmera (`%LOCALAPPDATA%\Jarvis3\workspaces\<job_id>`), nunca `C:\Users\...` inteiro.
     - Limites explícitos no `docker compose` (ex.: `browser_control` com `mem_limit: 2g`, `cpus: 2.0`, `shm_size: 512m` para Chromium).
- **Fallback caso Docker não esteja disponível:** o contrato do adapter `browser_control` permite rodar o mesmo worker em **processo filho isolado** no Windows (com kill de árvore de processos no timeout/cancel), migrando para container assim que Docker Desktop/WSL2 estiver ativo.

### 4.3 Desenho Detalhado do Slot `colab` (`remote_notebook`)

No P0, o `colab` existe **apenas como slot reservado no contrato do Job Runtime e no `config/teams.yaml`** (`status: disabled` / `not_implemented` até P1/P2). O objetivo é garantir que o núcleo não precise ser refatorado quando o primeiro caso remoto entrar.

#### Arquitetura de fluxo via Google Drive

```text
Usuário (voz): "Roda a análise do dataset X no Colab"
   │
   ▼
Orchestrator (Foreman) ──► Job Runtime.start(adapter="colab", job_type="remote_notebook", ...)
   │                           │  retorna < 200ms: status="started", job_id="j_042"
   │                           ▼
   │                    1. Empacota input sanitizado (sem segredos)
   │                       + notebook template parametrizado (.ipynb)
   │                    2. Upload via OAuth Drive (scope drive.file):
   │                       Drive:/Jarvis3/colab/in/j_042/
   │                         ├─ job_spec.json   (params, timeout, callback_mode)
   │                         ├─ run.ipynb       (template com células de coleta)
   │                         └─ payload/        (dados de entrada)
   │                    3. Disparo / execução no Colab (ver mecanismos abaixo)
   │                    4. Polling leve no Drive (intervalo 15–30s, sem travar voz):
   │                       Drive:/Jarvis3/colab/out/j_042/
   │                         ├─ heartbeat.json  (progresso / etapa atual)
   │                         ├─ result.json     (outcome + resumo curto + métricas)
   │                         └─ artifacts/      (gráficos, CSVs, modelo, notebook executado)
   ▼
Job Runtime marca job_done ──► Ledger registra ──► Narrator anuncia 1 vez (1–2 frases) + link Drive no HUD
```

#### Casos candidatos reais (onde o Colab realmente se paga)

1. **Análise pesada de dados / relatórios em lote:** processar dezenas de CSVs/PDFs grandes, gerar estatísticas e gráficos sem travar CPU/RAM da máquina de voz.
2. **Cargas GPU pontuais:** rodar inferência/embeddings locais em lote, Whisper grande em gravações longas ou experimentos de visão/áudio que exigiriam GPU dedicada.
3. **Prototipação Python isolada com dependências pesadas:** testar bibliotecas científicas (`torch`, `scikit-learn`, `polars`, etc.) sem sujar o ambiente Python do Windows.

#### Trade-offs honestos e riscos operacionais (sem "magia")

- **Colab é orientado a sessão interativa no browser:** não existe uma API REST oficial pública "fire-and-forget" da conta Colab Pro consumidor equivalente a um job batch de nuvem. Na implementação (P1/P2), existem 3 mecanismos realistas a escolher:
  1. **Semi-assistido (menor risco de quebra):** Jarvis prepara o notebook + dados no Drive e abre/envia o link pronto do Colab; o notebook executa e grava `result.json` no Drive, que o Jarvis detecta por polling e narra ao concluir.
  2. **Runtime persistente / worker via Drive queue (enquanto sessão estiver aberta):** um notebook "worker" aberto pelo Rodrigo no Colab monitora `Drive:/Jarvis3/colab/in/`, executa notebooks via `papermill` e escreve em `out/`. Zero automação frágil de login/CAPTCHA no browser.
  3. **Migração do mesmo slot para Cloud Run Jobs / Vertex Workbench (se precisar de headless 100% autônomo):** exige billing GCP à parte, mas reaproveita **exatamente o mesmo contrato** `remote_notebook` + ponte Drive sem mudar o núcleo.
- **Proibição explícita:** nunca tentar burlar CAPTCHA ou manter automação frágil de login Google via Playwright para simular clique no Colab.
- **Limites operacionais:** timeouts de ociosidade do Colab (desconexão após inatividade), limite diário de compute units/GPU da conta Pro e expiração de sessão Google — todos tratados no Job Runtime com `timeout_s`, detecção de perda de `heartbeat.json` e retorno explícito `outcome.failed("colab_timeout")` ou `outcome.unverified(...)`.
- **Regra de faseamento:** **P0 = apenas contrato e slot reservado no Registry.** Implementação real apenas em **P1/P2**, depois de o Rodrigo definir 1–2 casos de uso concretos (ver `docs/JARVIS_3.0_DECISOES_ABERTAS.md`).
