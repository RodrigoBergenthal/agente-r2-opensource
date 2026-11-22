# Jarvis 3.0 — Browser Worker (Docker + Playwright)

Worker isolado em container Docker que executa automação web via Playwright + Chromium em um perfil persistente dedicado (`/data/browser_profile`), expondo uma API HTTP/RPC mínima exclusivamente em `127.0.0.1:8765`.

## Pré-requisitos

- **Docker Desktop** para Windows com backend **WSL2** habilitado e em execução.
- Nenhum Playwright precisa ser instalado no host Windows (o host comunica apenas via HTTP local).

## Como subir o container

Na raiz do repositório:

```powershell
docker compose -f jarvis3/containers/browser/docker-compose.yml up -d --build
```

Para parar o container mantendo o perfil persistente (`jarvis3_browser_profile`):

```powershell
docker compose -f jarvis3/containers/browser/docker-compose.yml down
```

## Verificar saúde (`GET /health`)

```powershell
curl.exe -s http://127.0.0.1:8765/health
```

Resposta esperada:

```json
{"status":"healthy","browser":"chromium","active_jobs":0}
```

## Smoke manual (RPC / Voz)

### 1. Via RPC HTTP (`open_url` -> `fill` pt-BR -> `extract_text`)

```powershell
# 1) Abrir página (open_url)
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start `
  -H "Content-Type: application/json" `
  -d '{"job_id":"smoke-1","intent":"open_url","url":"https://httpbin.org/forms/post","selector":"","text":"","timeout_s":30}'

curl.exe -s http://127.0.0.1:8765/jobs/smoke-1/status
curl.exe -s http://127.0.0.1:8765/jobs/smoke-1/result

# 2) Preencher campo com acentos e cedilha em NFC (fill)
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start `
  -H "Content-Type: application/json; charset=utf-8" `
  -d '{"job_id":"smoke-2","intent":"fill","url":"","selector":"input[name=custname]","text":"análise de ação","timeout_s":30}'

curl.exe -s http://127.0.0.1:8765/jobs/smoke-2/result

# 3) Extrair texto visível da página (extract_text)
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start `
  -H "Content-Type: application/json" `
  -d '{"job_id":"smoke-3","intent":"extract_text","url":"","selector":"body","text":"","timeout_s":30}'

curl.exe -s http://127.0.0.1:8765/jobs/smoke-3/result
```

### 2. Smoke de busca com resultados (Bing `?q=` — estável no headless)

```powershell
Set-Content $env:TEMP\bing1.json '{"job_id":"bing-1","intent":"open_url","url":"https://www.bing.com/search?q=analise+de+acao","selector":"","text":"","timeout_s":30}'
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start -H "Content-Type: application/json" --data-binary "@$env:TEMP\bing1.json"
Start-Sleep 12
curl.exe -s http://127.0.0.1:8765/jobs/bing-1/result

Set-Content $env:TEMP\bing2.json '{"job_id":"bing-2","intent":"extract_text","url":"","selector":"body","text":"","timeout_s":30}'
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start -H "Content-Type: application/json" --data-binary "@$env:TEMP\bing2.json"
Start-Sleep 8
curl.exe -s http://127.0.0.1:8765/jobs/bing-2/result
```

### 3. Smoke DuckDuckGo (fill na landing — seletores)

A landing PT-BR (“Muda para o DuckDuckGo…”) **não** tem `input[name=q]` confiável. O worker tenta em sequência `#searchbox_input`, `textarea[name=q]`, etc. (fail-fast ~6s) e submete **Enter** em hosts de busca.

> **Bloqueio conhecido:** após o submit (ou `?q=` direto), o DDG headless no Docker frequentemente redireciona para `home-error/418` → `BROWSER_BLOCKED_CAPTCHA`. Isso **não** é CAPTCHA clássico; é anti-bot. Para resultados reais no browser, use Bing (`?q=`) ou `web_research`.

```powershell
Set-Content $env:TEMP\ddg1.json '{"job_id":"ddg-1","intent":"open_url","url":"https://duckduckgo.com","selector":"","text":"","timeout_s":30}'
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start -H "Content-Type: application/json" --data-binary "@$env:TEMP\ddg1.json"
Start-Sleep 10
curl.exe -s http://127.0.0.1:8765/jobs/ddg-1/result

Set-Content $env:TEMP\ddg2.json '{"job_id":"ddg-2","intent":"fill","url":"","selector":"","text":"analise de acao","timeout_s":18}'
curl.exe -s -X POST http://127.0.0.1:8765/jobs/start -H "Content-Type: application/json" --data-binary "@$env:TEMP\ddg2.json"
Start-Sleep 15
curl.exe -s http://127.0.0.1:8765/jobs/ddg-2/result
```

Esperado no fill: `Filled 'textarea[name=q]'` (ou `#searchbox_input`). Se cair em 418, `error_code=BROWSER_BLOCKED_CAPTCHA`.

> **Lembrete:** reconstrua após mudar `server.py` / `selector_fallbacks.py`:
> ```powershell
> docker compose -f "C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0\jarvis3\containers\browser\docker-compose.yml" up -d --build
> ```

### 4. Via voz no Jarvis 3.0

- *"Jarvis, busca análise de ação no Bing."* (caminho com resultados no browser)
- *"Jarvis, abre o DuckDuckGo e preenche análise de ação."* (valida fill/seletores; resultados podem bloquear 418)
- *"Jarvis, pesquisa análise de ação na web."* (`web_research` — fatos sem browser)

## Isolamento e Segurança

- **Bind estrito em loopback**: `127.0.0.1:8765:8765` (não acessível pela rede local).
- **Zero acesso ao host Windows**: somente o volume nomeado `jarvis3_browser_profile` é montado em `/data/browser_profile`.
- **Usuário não-root** (`pwuser`) e limites de recursos (`mem_limit: 1536m`, `cpus: 2.0`, `shm_size: 512m`).
- **Validação de URL**: apenas `http://` e `https://` são aceitos; esquemas perigosos como `file://` e `javascript:` são bloqueados com `BLOCKED_URL_SCHEME`.
