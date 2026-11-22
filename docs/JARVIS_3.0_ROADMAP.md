# Jarvis 3.0 — Roadmap Executável (Opção B)

**Data:** 2026-11-21  
**Base técnica:** [JARVIS_3.0_AUDITORIA_2.0.md](./JARVIS_3.0_AUDITORIA_2.0.md) (Fase 1 aprovada).  
**Documentos complementares da Fase 2:** `JARVIS_3.0_ARQUITETURA.md`, `JARVIS_3.0_CONTRATO_EQUIPES.md`, `JARVIS_3.0_GOOGLE_E_CONTAINERS.md`, `JARVIS_3.0_GAP_E_PORTO.md`, `JARVIS_3.0_UI_E_UX.md`, `JARVIS_3.0_HIGIENE.md` e [JARVIS_3.0_DECISOES_ABERTAS.md](./JARVIS_3.0_DECISOES_ABERTAS.md).

---

## 1. Premissas Travadas (Não Reabrir)

- **Opção B travada:** construir núcleo novo (`jarvis3/`) para voz, orquestração, job runtime, session ledger e HUD mínimo; portar e melhorar peças selecionadas de `jarvis2.0/Mark-LVI-main/` (mantido congelado apenas como referência).
- **`code_agent` Google-first:** backend preferido `antigravity` (Python SDK `google-antigravity` / CLI `agy`) com fallback `cursor` (portado de `actions/cursor_agent.py`, usando `agent.ps1` já instalado na máquina) atrás do **mesmo contrato de adapter**. Se houver atrito de auth/setup no SDK durante o P0, o P0 sobe estável com `cursor` e o P1 promove `antigravity` para default sem reescrever o orquestrador.
- **Conta Google AI Pro = plataforma de recursos:** Gemini Live, Grounding/Search, AI Studio, Google Drive e slot `colab` entram no desenho arquitetural por contrato, com ativação faseada (sem inflar o P0).
- **Fora do P0 (decidido):** Avatar 3D em CPU (`core/avatar*`), `dashboard/` phone, containers Docker, OAuth Google Workspace, Colab real, automação de casa e modo proativo.

---

## 2. Visão Geral das Fases

> **Prioridade Rodrigo (2026-11-21)** — fila viva (ver também `JARVIS_3.0_STATUS.md` §5):  
> ① **Refine/finish P1** — só **Calendar P1.4** + **Drive OAuth smoke** ativos; Speakers / OS utils / Gmail / Hermes real = **sob demanda**.  
> ② **P2: Colab real ONLY** — track ativo = adapter `colab` real; **casa / Home Assistant deferred** (on-demand ou após Colab; permanece nos entregáveis §P2 abaixo, sem prioridade agora).  
> ③ **Reformulação dashboard** — phone / HUD surface (elevado a passo próprio *após* P2 Colab, não misturar com P1).  
> ④ **P3 otimização** — proativo, jobs recorrentes, telemetria (inalterado).

```text
P0 (Núcleo B + Voz Livre + 4 Pilares)
  └─ Entrega diária usável: voz sem silêncio mid-tool, barge-in < 200ms, ledger, pt-BR,
     project_context, code_agent, web_research, agent_desktop, HUD mínimo, slot colab reservado.
        │
        ▼
P1 (Plataforma Google + Containers + Equipas)  ← agora: fechar Calendar + Drive smoke
  └─ code_agent default Google, browser_control em Docker, OAuth Google + Drive sync,
     Hermes/OpenBot/docs_bot por YAML, Calendar/Gmail/Docs, barge-in Speakers, utilitários OS.
        │
        ▼
P2 (Compute Remoto + Casa + …)
  └─ Adapter colab real (1º caso GPU/pesado), Home (Google Home ou Home Assistant),
     File API / Context Cache / NotebookLM.
        │
        ▼
Dashboard reformulação (phone / HUD)  ← passo próprio pós-P2 (Prioridade Rodrigo)
        │
        ▼
P3 (Otimização & Escala)
  └─ Modo proativo limpo (Companion), jobs recorrentes no Job Runtime,
     refinamento contínuo guiado por telemetria local.
```

---

## 3. Fases Detalhadas (P0 → P3)

### Fase P0 — Núcleo B Estável + Voz Livre + 4 Pilares

**Objetivo:** Substituir o chassi monolítico do 2.0 (`main.py` 3.376 linhas + `ui.py` 7.505 linhas) por um núcleo onde o canal Gemini Live **nunca** trava em tool longa, o usuário pode interromper a fala instantaneamente, a escrita em pt-BR funciona sem perder acentos e os 4 pilares locais (`project_context`, `code_agent`, `web_research`, `agent_desktop`) rodam com estabilidade diária.

**Entregáveis concretos:**
1. **Voice Host + Gemini Live (`voice/`):** loop assíncrono isolado de tools, `session_resumption_update`, stall watchdog sem bloquear `_receive_audio()`, e proibição estrutural de `send_client_content` com `tool_call` aberto (elimina o risco §4.1 da auditoria).
2. **Session Ledger (`ledger/`):** log append-only estruturado (`user_said`, `jarvis_spoke`, `job_started`, `job_progress`, `job_done`, `job_cancelled`, `disconnect`, `reconnect`) com flags `awaiting_speak` e `awaiting_user`, reconstrução determinística pós-reconnect e frase falada consciente (elimina `session_memory.py` e seus regexes frágeis, §4.2).
3. **Barge-in P0 (`voice/`):** perfil **Headset** como default (latência alvo **< ~200 ms**), corte local por comando curto (`"para"`, `"chega"`), hotkey `ESC` / Mute `F4` e drenagem de áudio em fatias ≤ 50 ms (resolve §4.3).
4. **Job Runtime (`jobs/`):** contrato único `start` / `status` / `cancel` / `result`, retorno imediato ao Live (< 200 ms com `status=started`), **nudge único** de conclusão (sem repetição), **lock por workspace** (impede dois edits simultâneos no mesmo repo), suporte a múltiplos jobs concorrentes em workspaces distintos e **reserva explícita do slot `colab` (`job_type: remote_notebook`)** no contrato e no registry (sem implementação ainda).
5. **HUD 3.0 mínimo (`hud/`):** PyQt6 enxuto e 100% thread-safe (`pyqtSignal` tipado, zero `processEvents`, zero `QTimer.singleShot` em worker thread, zero avatar 3D, zero `dashboard/`): barra de voz + nível mic + perfil Headset/Speakers + `F4`/`ESC`, badge de **Projeto Ativo**, **Painel de Jobs Ativos** com botão `Cancelar`, indicador de **Saúde da Sessão Live** (último reconnect/falha), **Painel de Conteúdo** (research/diffs/planos) + log sem typewriter + input de texto, e `ConfirmBanner` humano para ações destrutivas.
6. **Pipeline pt-BR de escrita (`ptbr/`):** função única `gerar → normalizar NFC/acentos → entrega Unicode/clipboard preservando o clipboard anterior → verificação`, compartilhada por todos os adapters de digitação (resolve §4.5).
7. **Pilar 1 — `project_context` (`adapters/`):** portado de `actions/project_context.py` + `_project_resolve.py` com `threading.Lock` no `projects.json`, eliminação de `active_fallback` silencioso quando o nome não bate e sincronização com o badge do HUD e o Ledger.
8. **Pilar 2 — `code_agent` (`adapters/`):** contrato único (`ask` / `plan` / `edit`, cancelamento real de processo/task, lock por workspace, política de confirmação por voz para `edit`). Smoke test do backend `antigravity` (`google-antigravity` SDK) no início do P0; backend `cursor` (portado de `actions/cursor_agent.py`, assíncrono cancelável) pronto como fallback imediato sob o mesmo contrato.
9. **Pilar 3 — `web_research` fundido (`adapters/`):** fusão de `web_research.py` + `web_search.py` (absorvendo modo `compare`, circuit breaker 429 e Grounding Gemini), lock em `_cache_get`, bloqueio SSRF em `fetch_page`, preservação de `outcome.ask` para desambiguação e execução como job não-bloqueante quando aprofundar.
10. **Pilar 4 — `agent_desktop` pt-BR (`adapters/`):** portado de `actions/agent_desktop.py` usando o pipeline pt-BR, lock em `_LAST`, correção da regex `_COMBO` e confirmação por voz restrita a ações destrutivas.
11. **Telemetria local simples (`ledger/` / `config/`):** registro leve em disco (JSONL) de duração de jobs, taxa de reconnects/hora, latência medida de barge-in e taxa de erros por adapter.
12. **Higiene & Smoke Tests:** `jarvis3/` limpo (sem dead code do 2.0), segredos isolados em `.env`/keyring (nunca em JSON misto), suíte `pytest` cobrindo contrato do Job Runtime, Session Ledger, pipeline pt-BR e mocks de `code_agent`/`web_research`.

**Dependências:**
- Decisão #1 (validação de auth do `google-antigravity` SDK na conta AI Pro vs arranque com fallback `cursor`) e Decisão #2 (confirmação do setup de Headset default) em [JARVIS_3.0_DECISOES_ABERTAS.md](./JARVIS_3.0_DECISOES_ABERTAS.md).
- `GEMINI_API_KEY` funcional e `agent.ps1` (já presente) ou `google-antigravity` autenticado.

**Critérios de aceite testáveis por voz (P0):**
- [ ] **Voz livre em job longo:** disparar tarefa de 30–90 s no `code_agent` e manter conversa normal de 3 turnos enquanto ela roda, sem corte de áudio, sem travamento do Live e com anúncio **único** ao concluir.
- [ ] **Progresso real e cancelamento:** perguntar `"como vai?"` e receber status real (tempo decorrido + etapa); dizer `"cancela"` e verificar encerramento real do processo/task no sistema operacional em < 3 s.
- [ ] **Barge-in Headset:** durante resposta falada longa do Jarvis, interromper dizendo `"para"` ou falando por cima e medir corte do playback em **< ~200 ms** (confirmado na telemetria local).
- [ ] **Escrita pt-BR:** ditar frase com `á, é, í, ó, ú, ã, õ, ç` para `agent_desktop` digitar no Notepad/editor ativo; texto aparece 100% íntegro e o conteúdo prévio do clipboard do usuário é preservado.
- [ ] **Reconnect consciente:** forçar queda de rede/socket do Live durante ou logo após um job; ao reconectar, Jarvis fala espontaneamente o estado real restaurado do Ledger sem repetir o job nem perder o projeto ativo.
- [ ] **Segurança de projeto e edit:** tentar rodar `edit` em nome de projeto inexistente resulta em pedido explícito de confirmação/escolha (nunca fallback silencioso); `edit` no projeto ativo só executa após confirmação por voz (`"sim"` / `"pode"`).
- [ ] **Pesquisa web limpa:** perguntar preço/notícia com termo ambíguo gera desambiguação (`outcome.ask`) por voz e entrega síntese falada sem abrir browser.
- [ ] **Slot Colab reservado:** o registry reconhece `adapter: colab` (`job_type: remote_notebook`) no schema validado por `pytest`, retornando `unverified`/`not_implemented` limpo se invocado no P0.
- [ ] **Passar 8/8 frases do Dia Golden Path (Seção 4).**

---

### Fase P1 — Plataforma Google + Containers + Equipas

**Objetivo:** Ativar o ecossistema Google AI Pro (auth única + Drive + Workspace opt-in), isolar automação pesada de browser em container Docker local, promover `antigravity` para default do `code_agent` (se P0 usou Cursor), plugar as equipas externas (Hermes, OpenBot, `docs_bot`) via YAML e calibrar o uso em Speakers.

**Entregáveis concretos:**
1. **`code_agent` default Google:** se o P0 subiu em fallback `cursor`, migrar o default em `config/teams.yaml` para `antigravity` (`google-antigravity` SDK / CLI `agy`) mantendo `cursor` como fallback automático em caso de erro de auth/quota.
2. **`browser_control` em container Docker local:** portar `actions/browser_control.py` para worker containerizado atrás do mesmo contrato `start/status/cancel/result`, trocando `el.type(delay=50)` por `fill()`/Unicode pt-BR rápido, padronizando 100% em `outcome.*` e isolando RAM/CPU do Playwright fora do processo da voz (resolve §3 e §4.5).
3. **OAuth Google único + Drive Sync (`google/` + `memory/`):** fluxo OAuth local único com scopes mínimos opt-in e segredos estritamente fora do Drive; sincronização de memória fria (`memory_manager` + research packs + planos/artefatos) com pasta dedicada no Google Drive.
4. **Conectores Google Workspace (opt-in conforme Decisão #4):** Calendar, Gmail e Docs sob o mesmo OAuth único (com política de confirmação por voz para envio de e-mail / criação ou alteração de eventos).
5. **Adapters de Equipas por YAML (`config/teams.yaml` + `adapters/`):** integração de `hermes_squad`, `openbot_builder` e `docs_bot` atrás do contrato único de jobs (status no HUD, cancelamento, `outcome` + `<<<UNTRUSTED>>>`).
6. **Perfil Speakers calibrado do Barge-in:** ativar `EchoGuard` (`core/echo.py`) calibrado por perfil de saída + fluxo de teste guiado em Settings 3.0 + fallback hotkey para ambientes sem headset.
7. **Utilitários locais enxutos (`adapters/`):**
   - `file_controller` (absorvendo `desktop.organize`, mantendo confinamento em `Path.home()`, `send2trash`, `undo`, `voice_confirm`, e `find`/`disk_usage` canceláveis).
   - `open_app` (com pipeline pt-BR no fallback `_desktop_search`).
   - `computer_settings` (apenas ações de OS: volume, brilho, dark mode, `shutdown`/`restart`/`wifi` com `ConfirmBanner`; sem atalhos cegos).
   - `screen_processor` (multi-monitor DPI-aware 100% lazy).

**Dependências:**
- P0 estável (8/8 no Dia Golden Path).
- Decisões #3 (Docker Desktop/WSL2), #4 (escopos OAuth Google iniciais), #5 (endpoints/protocolo reais de Hermes e OpenBot) e #6 (`reminder.py` local vs Google Calendar/Tasks) em [JARVIS_3.0_DECISOES_ABERTAS.md](./JARVIS_3.0_DECISOES_ABERTAS.md).

**Critérios de aceite testáveis por voz (P1):**
- [ ] **Browser isolado:** pedir `"abre o site X, preenche o campo de busca com 'análise de ação' e me lê o resultado"`; Playwright executa dentro do container local sem aumentar latência do áudio da voz, digita acentos corretamente e pode ser cancelado por voz.
- [ ] **Drive Sync sem vazamento:** pedir `"salva o resumo dessa pesquisa no meu Drive"`; arquivo aparece na pasta configurada do Drive e verificação automatizada confirma zero `.env`/tokens sincronizados.
- [ ] **Equipas por YAML:** pedir `"manda o Hermes criar o protótipo X"` ou `"pede pro docs_bot resumir a especificação Y"`; job aparece no Painel de Jobs com o nome da equipa, permite `"como vai?"` e anuncia conclusão uma única vez.
- [ ] **Workspace opt-in (se aprovado na Decisão #4):** pedir `"o que eu tenho na agenda amanhã?"` e `"cria um evento sexta às 15h"` (este exigindo confirmação por voz antes de gravar).
- [ ] **Barge-in Speakers:** em modo Speakers (sem headset), tocar resposta de 15 s sem gerar auto-interrupção pelo próprio eco e ainda permitir corte por `"para"` ou hotkey `ESC`.
- [ ] **Utilitários OS:** `"aumenta o volume pra 60%"`, `"abre o VS Code"` e `"move os PDFs do Desktop pra pasta Documentos"` executam sem `pyautogui` ASCII e respeitam a política de confirmação.

---

### Fase P2 — Compute Remoto (Colab) + Casa + Opcionais

**Objetivo:** Preencher o slot remoto `colab` com um caso de uso concreto de GPU/análise pesada, conectar automação residencial no stack escolhido pelo Rodrigo, habilitar leitura de documentos extensos via plataforma Google e avaliar opcionais adiados do P0 (dashboard phone isolado e avatar leve) apenas se houver demanda real.

**Entregáveis concretos:**
1. **Adapter `colab` real (`job_type: remote_notebook`):** implementação concreta sobre o slot já reservado no P0, trocando inputs/outputs via Google Drive, acompanhando execução assíncrona no Job Runtime (tratando timeout/expiração de sessão sem travar a voz) e entregando o 1º caso de uso real definido pelo Rodrigo.
2. **Automação da Casa (`home_bot`):** adapter único conectado ao stack escolhido na Decisão #7 (**Google Home/Nest** ou **Home Assistant**), respeitando a política de confirmação para comandos críticos (ex.: trancas/alarmes).
3. **File API + Context Cache + NotebookLM (via Google AI Pro):** evoluir `file_processor` para enviar PDFs/áudios/repos longos à File API / Context Cache (e ponte com NotebookLM conforme disponibilidade confirmada), evitando estourar memória local.
4. **`dashboard/` phone isolado:** reescrever/isolar em serviço ou container separado do processo de voz, corrigindo as falhas auditadas (`login.html` `maxlength="6"` vs chave de 8 chars e endpoint `/api/wake` desconectado, §4.6 e §6.4). **Prioridade Rodrigo 2026-11-21:** tratar como passo próprio **após** Colab/casa/File API (não em paralelo com refine P1).
5. **Avatar opcional leve *(estritamente condicional à demanda)*:** indicador animado leve (SVG/GPU ou toggle desativável), nunca reintroduzindo rasterização 3D em CPU na thread Qt.

**Dependências:**
- P1 estável (OAuth Google + Drive sync + Docker operacional).
- Decisões #7 (stack de casa) e #8 (1º caso de uso real do Colab) em [JARVIS_3.0_DECISOES_ABERTAS.md](./JARVIS_3.0_DECISOES_ABERTAS.md).

**Critérios de aceite testáveis por voz (P2):**
- [ ] **Colab ponta a ponta:** dizer `"roda o notebook de <caso de uso> no Colab"`; voz continua livre durante a execução, HUD exibe status remoto e ao concluir Jarvis narra o resumo em 1–2 frases com link/artefato salvo no Drive.
- [ ] **Casa por voz:** dizer `"apaga a luz do escritório"` / `"ativa cena trabalho"` e receber confirmação real de estado (`done` vs `unverified` se o dispositivo não responder).
- [ ] **Documento extenso:** soltar um PDF de 100+ páginas no HUD e perguntar `"quais são os riscos da seção 4?"`; resposta chega via File API / Context Cache sem travar a GUI nem estourar o contexto do Live.
- [ ] **Opcionais sob demanda:** se ativados, `dashboard/` funciona via celular sem bloquear a voz local (login de 8 chars funcional) e o avatar opcional mantém uso de CPU na thread Qt dentro do budget mínimo.

---

### Fase P3 — Otimização & Escala

**Objetivo:** Transformar o núcleo estável em um assistente de longo prazo que antecipa rotinas sem ser intrusivo e melhora continuamente com base em métricas reais coletadas no uso diário.

**Entregáveis concretos:**
1. **Modo Proativo limpo (Companion):** reescrito do zero no Orquestrador (descartando `actions/proactive.py` legado), 100% em pt-BR, com janelas de silêncio configuráveis e regra rígida de **nunca** interromper jobs ativos ou fala do usuário.
2. **Jobs recorrentes no Job Runtime:** agendador interno enxuto substituindo `actions/background_monitor.py` (ex.: briefing matinal, checagem periódica de PRs/builds/preços com entrega única no HUD + voz quando oportuno).
3. **Refinamento orientado por telemetria local:** revisão dos logs JSONL coletados desde o P0 para ajustar thresholds de barge-in, timeouts por adapter, política de reconexão do Live (meta: zero perda de contexto percebida) e roteamento automático entre Gemini Flash (passes rápidos) e Pro (raciocínio profundo).

**Dependências:**
- P1/P2 em uso real por pelo menos 2 semanas com telemetria local acumulada.

**Critérios de aceite testáveis por voz (P3):**
- [ ] **Proativo respeitoso:** briefing matinal dispara apenas fora de chamadas/jobs ativos e pode ser silenciado por `"agora não"` sem voltar a insistir no mesmo ciclo.
- [ ] **Job recorrente gerenciável por voz:** `"todo dia às 8h checa o status do projeto X e me avisa"` cria agendamento visível no HUD e cancelável por `"cancela o agendamento das 8h"`.
- [ ] **Métricas saudáveis:** telemetria local comprova latência mediana de barge-in Headset < 200 ms, 100% de retomadas de reconnect sem repetição de job e zero crashes de thread Qt em 7 dias de uso contínuo.

---

## 4. Dia Golden Path (P0) — 8 Frases de Teste por Voz

O P0 **só é considerado concluído** quando as **8 frases abaixo** passarem ponta a ponta em uma sessão contínua real no Windows (perfil Headset), sem editar código no meio do teste.

| # | Cenário | Frase de teste (voz do Rodrigo) | Comportamento esperado — Voz | Comportamento esperado — HUD | Comportamento esperado — Ledger |
| :---: | --- | --- | --- | --- | --- |
| **1** | **Job longo + conversa livre** | *"Jarvis, pede pro agente de código analisar a arquitetura da pasta `jobs` e me explicar os riscos; enquanto isso, me resume em duas frases o que é um lock reentrante."* | Enfileira o job (`status=started`) em < 200 ms, confirma brevemente que disparou a análise e **responde imediatamente** sobre lock reentrante sem silêncio mid-tool. | Painel de Jobs exibe `job_#1` (`code_agent:ask`, `running`, cronômetro ativo); barra de voz alterna `THINKING → SPEAKING → LISTENING` normalmente. | `user_said` → `job_started(id, adapter=code_agent, mode=ask)` → `jarvis_spoke` (resposta da conversa livre) sem bloquear eventos. |
| **2** | **"Como vai?" / "Terminou?"** | *(Durante o job #1)* *"Como vai aquela análise?"* → *(Ao finalizar)* *"Terminou?"* | Durante execução, informa etapa/tempo real do `job_#1`. Ao terminar, faz **exatamente 1 aviso** com síntese curta (1–2 frases); se perguntado `"terminou?"`, confirma usando o resultado já gravado sem reexecutar. | Cronômetro atualiza em tempo real; ao concluir, card muda para `done` e relatório completo aparece no Painel de Conteúdo. | `job_progress` → `job_done(id, outcome=done)` → `awaiting_speak=true` → `jarvis_spoke` (aviso único) → `awaiting_speak=false`. |
| **3** | **Cancelamento por voz** | *"Pede pro agente de código revisar todos os testes do projeto... espera, cancela esse job agora."* | Dispara `job_#2` e, ao ouvir `"cancela"`, interrompe a execução real (mata subprocesso/task) e confirma em 1 frase: *"Cancelei a revisão dos testes."* Nenhum aviso tardio de conclusão aparece depois. | Card `job_#2` muda de `running` para `cancelled` em < 3 s (botão `Cancelar` desabilita); zero processo órfão (`agent`/`agy`) no Windows. | `job_started(id=#2)` → `user_said("cancela...")` → `job_cancelled(id=#2, reason=user_voice)` → `jarvis_spoke`. |
| **4** | **Barge-in `"para"`** | *"Me explica em detalhes a história completa do protocolo TCP."* → *(após 2 s de fala do Jarvis)* *"Para."* | Áudio do Jarvis corta em **< ~200 ms** (drenagem em fatias ≤ 50 ms), não continua falando o restante do buffer e entra em `LISTENING` limpo aguardando o próximo comando. | Barra de voz muda imediatamente de `SPEAKING` para `LISTENING`; telemetria registra `barge_in_latency_ms < 200`. | `user_said` → `jarvis_spoke(interrupted=true, trigger=barge_in_para)` sem turno fantasma subsequente. |
| **5** | **Escrita pt-BR com acentos** | *(Com Bloco de Notas focado e texto `"ORIGINAL_CLIP"` no clipboard)* *"Digita na janela ativa: Atenção, a revisão técnica concluída está ótima, ação imediata!"* | Executa `agent_desktop` via pipeline pt-BR e confirma: *"Pronto, digitei no Bloco de Notas."* | Log exibe ação `agent_desktop:type` (`done`); no Bloco de Notas o texto sai com **todos os acentos e `ç` intactos** e `Ctrl+V` depois ainda cola `"ORIGINAL_CLIP"`. | `user_said` → `job_started(adapter=agent_desktop)` → `job_done(outcome=done)` → `jarvis_spoke`. |
| **6** | **Reconnect com retomada consciente** | *(Disparar um job de pesquisa ou código e desconectar/reconectar a rede por ~10 s)* → *(ao voltar, sem o usuário repetir)* | Assim que o Live reconecta, o Jarvis anuncia espontaneamente o estado real: *"Reconectei — o job X ainda está rodando / já terminou com [resumo]"*, preservando o projeto ativo e sem duplicar o job. | Indicador de Saúde da Sessão Live mostra `RECONNECTING → CONNECTED (ledger restaurado)` com timestamp do último reconnect; Painel de Jobs mantém o mesmo `job_id`. | `disconnect` → `reconnect(resumed_from_ledger=true)` → leitura de `awaiting_speak`/jobs ativos → `jarvis_spoke` de retomada. |
| **7** | **Troca de projeto + `code_agent` `ask`/`edit` com confirmação** | *"Troca o projeto ativo para Jarvis 3.0, vê qual é o arquivo principal de entrada e depois adiciona um comentário de versão no topo."* | Troca o projeto no `project_context`; executa `ask` (read-only) sem pedir permissão; **para antes do `edit`** e pede confirmação explícita por voz (*"Posso editar o arquivo X no projeto Jarvis 3.0?"*); só executa o `edit` após ouvir *"Sim, pode"*. | Badge de **Projeto Ativo** muda para `Jarvis 3.0` antes da leitura; card `edit` entra em `awaiting_confirm` até o `"Sim, pode"` e exibe o diff no Painel de Conteúdo ao concluir. | `project_switched(Jarvis 3.0)` → `job_started/done(mode=ask)` → `awaiting_user(confirm_edit)` → `user_said("Sim, pode")` → `job_started/done(mode=edit)`. |
| **8** | **Pesquisa web com desambiguação** | *"Pesquisa o preço atual da ação da Apple... quer dizer, da Maçã ou Apple mesmo?"* *(ou termo ambíguo ouvido, ex.: *"quanto tá o curso de Rust do zero?"* quando há múltiplos alvos)* | `web_research` fundido detecta ambiguidade e retorna `outcome.ask`; Jarvis pergunta objetivamente por voz qual alvo pesquisar; após a resposta, entrega preço/fatos em 2 frases **sem abrir navegador**. | Painel de Conteúdo exibe fontes e resumo estruturado com tags `<<<UNTRUSTED>>>` sanitizadas; nenhum browser nativo ou Playwright é aberto. | `user_said` → `job_done(outcome=ask)` → `awaiting_user(disambiguate)` → `user_said` → `job_started/done(adapter=web_research, outcome=done)` → `jarvis_spoke`. |

**Regra de saída do P0:** qualquer falha em um dos 8 cenários acima (ex.: silêncio mid-tool, perda de acento em pt-BR, barge-in > 250 ms no Headset, edição sem confirmação ou duplicação de job após reconnect) **bloqueia** o início da Fase P1 até ser corrigida e retestada com `pytest` + teste de voz.
