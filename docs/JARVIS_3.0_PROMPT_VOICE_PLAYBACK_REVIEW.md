# Jarvis 3.0 — Prompt de REVIEW: TTS playback (choppy → blocking writer)

**Quando usar:** Opus 5.5 já shipou o hotfix de TTS picado; Neon **só revisa** (não reimplementa).  
**Modelo:** Gemini Neon (**swarm ok** para leitura/diff).  
**Workspace:** `C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0`  
**Opção B:** docs + leitura `jarvis3/` — **sem** reescrever a fatia; **sem** `jarvis2.0/` edits; **sem commit** unless asked.  
**Baseline:** hotfix Opus 2026-11-21 · **337 passed** · STATUS one-liner já regista o patch.  
**Contexto a anexar (chat novo):** este ficheiro + `docs/JARVIS_3.0_STATUS.md` (linha hotfix áudio TTS).

---

## 0. Bloco pronto para colar (Gemini Neon)

```text
MISSÃO (REVIEW ONLY — NÃO reimplementar): rever o hotfix Opus 5.5 de TTS picado no Jarvis 3.0 (SoundDeviceAudioIO playback). Aprovar para smoke de campo OU apontar bugs críticos com patch MÍNIMO. Sem expandir escopo.

Workspace: C:\Users\Rodrigo Bergenthal\Desktop\Jarvis 3.0
Opção B: só jarvis3/ (+ docs STATUS se precisares checkbox). jarvis2.0/ congelado — SÓ LER se precisares comparar intent de playback. Sem secrets. Sem commit a menos que eu peça.

O QUE MUDOU (notas Opus — verifica no código, não assumas):
- SoundDeviceAudioIO (jarvis3/voice/audio_io.py): RawOutputStream SEM callback; 24kHz mono int16; blocksize 1200.
- Daemon thread jarvis3:playback_writer: condition var; batches até 9600 bytes (200ms); stream.write bloqueante (GIL released).
- Porquê thread e não asyncio.to_thread: write_playback fica non-blocking; VoiceHost intocado.
- write_playback descarta trailing odd byte; drain_playback limpa queue e devolve discarded em fatias 50ms; is_playing true enquanto queued OU writing.
- Underrun: underflow_count; backlog_underflow_count (só quando ainda há áudio na queue — starve mid-speech); warn ≤1/5s; start() loga device buffer; output_latency opcional (default None=v2; "high" se preciso).
- start() faz reset de _closed / idempotente se já started (bug: stop→start deixava áudio morto).
- close() acorda writer, join ≤1s, stop/close streams.
Inalterado (NÃO mexer / NÃO re-arquitetar): mic 16k 20ms callback, duplex, SPEAKING blocks upstream, EchoGuard, local_stop, MockAudioIO.
Risco conhecido (aceitável se = v2): interrupt pode soar até ≤200ms + device buffer (~400ms worst no MME aqui); sem abort() durante write.
Ficheiros: jarvis3/voice/audio_io.py, jarvis3/tests/test_audio_io_sounddevice.py (novo, 7 testes), STATUS one-liner. Suite 337 passed.

TAREFAS DO REVIEW:
1) Ler diff / audio_io.py + tests/test_audio_io_sounddevice.py.
2) Confirmar que o design casa com intent de playback do v2: writes bloqueantes em lotes, SEM silence-pad underruns que picavam o TTS.
3) Flag bugs/regressões: thread safety, drain/barge-in timing, close/restart, odd bytes, is_playing, underrun counters.
4) Sugere patches MÍNIMOS SÓ se crítico; senão APROVA para field smoke do Rodrigo.
5) NÃO expandir para port completo de audio_devices / WASAPI probe (depois) nem reflow do VoiceHost / barge-in / EchoGuard / local_stop / mic-block — a menos que finds um buraco crítico.
6) Sem commit unless asked.
7) Se o padrão do STATUS tiver checkbox de review desta hotfix, marca/atualiza; senão deixa nota curta no STATUS só se aprovares ou bloqueares.

FORA DE ESCOPO:
- Reimplementar o writer / redesenhar playback
- Barge-in / EchoGuard / local_stop redesign
- Port full audio_devices WASAPI
- P1.2d / browser / Drive / outras fatias

ACEITE DO REVIEW:
- [ ] Diff bate com as notas Opus acima (ou desvios listados)
- [ ] Intent v2 (blocking batched writes, no silence-pad underrun) confirmado OU gap crítico apontado
- [ ] Verdict: APPROVE smoke | BLOCK com 1–3 patches mínimos + razão
- [ ] Sem regressão deliberada em mic/duplex/MockAudioIO/VoiceHost
- [ ] Relatório curto: findings + go/no-go para smoke 3–5 min

Depois do APPROVE (Rodrigo, não Neon): restart do host + smoke voz 3–5 min (checklist abaixo no ficheiro do prompt).
```

---

## 1. Notas Opus (referência factual para o revisor)

Usar como checklist contra o código — não como licença para reescrever.

| Área | Essência |
| --- | --- |
| Output stream | `RawOutputStream`, **sem** callback; 24 kHz mono int16; `blocksize=1200` |
| Writer | Daemon `jarvis3:playback_writer`; condition var; batches ≤9600 B (200 ms); `stream.write` bloqueante |
| Porquê thread | `write_playback` permanece non-blocking; `VoiceHost` intacto (evitar `asyncio.to_thread`) |
| Queue hygiene | Odd trailing byte dropped; `drain_playback` clears + returns discarded em fatias 50 ms |
| `is_playing` | True se queued **ou** writing |
| Underrun | `underflow_count`; `backlog_underflow_count` só com áudio ainda queued; warn ≤1/5s; log device buffer no `start()`; `output_latency` opcional (`None`=v2) |
| Lifecycle | `start()` idempotente / reset `_closed`; `close()` wake + join ≤1s + stop/close |
| Inalterado | Mic 16k/20ms callback, duplex, SPEAKING upstream block, EchoGuard, local_stop, MockAudioIO |
| Risco | Interrupt tail ≤200 ms + device buffer (~400 ms worst MME); sem `abort()` mid-write — paridade v2 |
| Testes | `jarvis3/tests/test_audio_io_sounddevice.py` (7) · suite **337** passed |

**Não re-arquitetar:** barge-in / EchoGuard / local_stop / mic-block; full `audio_devices` WASAPI probe (depois); fluxo `VoiceHost`.

---

## 2. Smoke voz (Rodrigo — após APPROVE Neon)

**Antes:** restart do host Jarvis 3.0 (processo limpo após o hotfix).  
**Ambiente:** colunas / layout habitual; **Comunicações = Não fazer nada** (evitar side-jobs a poluir o teste de TTS).  
**Duração:** 3–5 min.

Checklist:

1. **Arranque:** Live sobe; mic OK; primeira fala do Jarvis **contínua** (não picada / não “stutter” a cada ~50 ms).
2. **Frases longas:** pedir resposta falada longa (ex. explicar algo em 20–40 s) — timbre estável, sem underrun audível mid-speech.
3. **Turnos curtos:** 3–5 Q&A rápidos — sem áudio morto após o 2º/3º turno (regressão stop→start).
4. **Barge-in / “para”:** interromper mid-fala; corte aceitável (pode soar até ~200 ms + buffer device); volta a LISTENING e responde de novo limpo.
5. **Sem regressão mic:** enquanto SPEAKING, eco/headset comporta-se como antes; sem duplex partido.
6. **Logs (se abrir):** `backlog_underflow_count` / warns de underrun — zero ou raros em fala normal; se flood mid-speech → FAIL + colar log.
7. **PASS/FAIL:** anotar no STATUS (hotfix TTS) — PASS fecha review+smoke; FAIL → patch mínimo (não redesign).

---

## 3. Como usar

1. Neon swarm · cola **só** o bloco `text` da **§0**.  
2. Se APPROVE → Rodrigo faz restart host + smoke §2.  
3. Se BLOCK → Neon (ou Cursor se “faz tu”) aplica **só** os patches mínimos listados; depois re-review curto ou smoke directo.
4. P1.2d e resto do roadmap **não** entram nesta fatia.
