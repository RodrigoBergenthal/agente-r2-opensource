"""Offline tests for Conversation Memory (profile.md, digests, prompt injection, router, Drive upsert)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
import re
import time
from typing import Any

import pytest

from jarvis3.app import JarvisApp
from jarvis3.config.prompts import load_system_prompt
from jarvis3.events import BaseEvent
from jarvis3.google.config import load_google_config
from jarvis3.google.drive import DriveClient
from jarvis3.hud.bridge import NullUiBridge
from jarvis3.memory.conversation import (
    IDLE_FLUSH_S,
    PROFILE_CATEGORIES,
    PROMPT_CORE_CHARS,
    PROMPT_INDEX_CHARS,
    PROMPT_MAX_DIGESTS,
    ConversationMemoryStore,
    backfill_prior_ledgers,
    build_deterministic_digest,
    build_live_clock_block,
    build_memory_prompt_block,
    compose_live_system_instruction,
)
from jarvis3.memory.projects import ProjectContextManager
from jarvis3.voice import FakeLiveSession, MockAudioIO


class _FakeClock:
    def __init__(self, start_ts: float) -> None:
        self.now = float(start_ts)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


class _InMemoryDriveFiles:
    """Offline Drive v3 files() mock supporting list, create, and update."""

    def __init__(
        self,
        store: dict[str, dict[str, Any]],
        stats: dict[str, int],
        delay_s: float = 0.0,
    ) -> None:
        self._store = store
        self._stats = stats
        self._delay_s = delay_s

    @staticmethod
    def _extract_media_text(media_body: Any) -> str:
        if media_body is None:
            return ""
        fd = getattr(media_body, "_fd", None)
        if fd is not None and hasattr(fd, "getvalue"):
            raw = fd.getvalue()
            if isinstance(raw, bytes):
                return raw.decode("utf-8", errors="replace")
            return str(raw)
        return ""

    def list(self, **kwargs: Any) -> Any:
        store = self._store
        q = str(kwargs.get("q") or "")

        class _Exec:
            def execute(self) -> dict[str, Any]:
                m_name = re.search(r"name = '([^']+)'", q)
                m_parent = re.search(r"'([^']+)' in parents", q)
                want_folder = "mimeType = 'application/vnd.google-apps.folder'" in q
                want_non_folder = "mimeType != 'application/vnd.google-apps.folder'" in q
                target_name = m_name.group(1) if m_name else None
                target_parent = m_parent.group(1) if m_parent else None

                matches: list[dict[str, Any]] = []
                for fid, item in store.items():
                    if target_name is not None and item.get("name") != target_name:
                        continue
                    is_folder = (
                        item.get("mimeType") == "application/vnd.google-apps.folder"
                    )
                    if want_folder and not is_folder:
                        continue
                    if want_non_folder and is_folder:
                        continue
                    parents = item.get("parents") or []
                    if target_parent == "root":
                        if parents:
                            continue
                    elif target_parent is not None:
                        if target_parent not in parents:
                            continue
                    matches.append(
                        {
                            "id": fid,
                            "name": item.get("name") or "",
                            "webViewLink": f"https://drive.google.com/file/d/{fid}",
                        }
                    )
                return {"files": matches}

        return _Exec()

    def create(self, **kwargs: Any) -> Any:
        store = self._store
        stats = self._stats
        delay_s = self._delay_s
        body = dict(kwargs.get("body") or {})
        media_text = self._extract_media_text(kwargs.get("media_body"))
        if media_text and "content" not in body:
            body["content"] = media_text

        class _Exec:
            def execute(self) -> dict[str, Any]:
                if delay_s > 0 and body.get("mimeType") != "application/vnd.google-apps.folder":
                    time.sleep(delay_s)
                fid = f"id_{len(store) + 1}"
                store[fid] = body
                if body.get("mimeType") != "application/vnd.google-apps.folder":
                    stats["creates"] += 1
                return {
                    "id": fid,
                    "name": body.get("name") or "unnamed",
                    "webViewLink": f"https://drive.google.com/file/d/{fid}",
                }

        return _Exec()

    def update(self, **kwargs: Any) -> Any:
        store = self._store
        stats = self._stats
        delay_s = self._delay_s
        file_id = str(kwargs.get("fileId") or "")
        body = dict(kwargs.get("body") or {})
        media_text = self._extract_media_text(kwargs.get("media_body"))

        class _Exec:
            def execute(self) -> dict[str, Any]:
                if delay_s > 0:
                    time.sleep(delay_s)
                existing = store[file_id]
                if "content" in body:
                    existing["content"] = body["content"]
                elif media_text:
                    existing["content"] = media_text
                if body.get("name"):
                    existing["name"] = body["name"]
                stats["updates"] += 1
                return {
                    "id": file_id,
                    "name": existing.get("name") or "",
                    "webViewLink": f"https://drive.google.com/file/d/{file_id}",
                }

        return _Exec()


class _InMemoryDriveService:
    def __init__(self, *, delay_s: float = 0.0) -> None:
        self.store: dict[str, dict[str, Any]] = {}
        self.stats: dict[str, int] = {"creates": 0, "updates": 0}
        self._delay_s = delay_s

    def files(self) -> _InMemoryDriveFiles:
        return _InMemoryDriveFiles(self.store, self.stats, delay_s=self._delay_s)

    def folder_id(self, name: str, parent_id: str | None = None) -> str | None:
        for fid, item in self.store.items():
            if item.get("mimeType") != "application/vnd.google-apps.folder":
                continue
            if item.get("name") != name:
                continue
            parents = item.get("parents") or []
            if parent_id is None and not parents:
                return fid
            if parent_id is not None and parent_id in parents:
                return fid
        return None

    def find_files(self, name: str, parent_id: str) -> list[dict[str, Any]]:
        return [
            item
            for item in self.store.values()
            if item.get("mimeType") != "application/vnd.google-apps.folder"
            and item.get("name") == name
            and parent_id in (item.get("parents") or [])
        ]


def _make_fake_session_factory(session: FakeLiveSession):
    async def _factory(resumption_handle: str | None = None) -> FakeLiveSession:
        return session

    return _factory


# ---------------------------------------------------------------------------
# 1. Profile remember/forget, 6 categories + fallback, ProjectContext isolation
# ---------------------------------------------------------------------------


def test_profile_remember_forget_all_categories_and_project_context_isolation(
    tmp_path: Path,
) -> None:
    memory_dir = tmp_path / "memory"
    store = ConversationMemoryStore(memory_dir)

    # Independent ProjectContextManager with its own projects.json
    repo_dir = tmp_path / "meu_repo"
    repo_dir.mkdir()
    projects_file = tmp_path / "projects.json"
    pm = ProjectContextManager(projects_file, search_roots=(tmp_path,))
    pm.set_project(str(repo_dir), alias="Repo Principal")
    before_projects_json = projects_file.read_text(encoding="utf-8")

    # Remember one fact in each of the 6 categories
    for cat in PROFILE_CATEGORIES:
        ok, msg, rel_paths = store.remember(cat, f"chave_{cat}", f"valor_{cat}")
        assert ok is True, msg
        assert rel_paths == ["profile.md", "index.md"]

    # Unknown category falls back to "notes"
    ok, _, rel_paths = store.remember("categoria_inexistente", "extra", "valor extra")
    assert ok is True
    assert rel_paths == ["profile.md", "index.md"]

    profile = store.load_profile()
    for cat in PROFILE_CATEGORIES:
        assert any(k == f"chave_{cat}" and v == f"valor_{cat}" for k, v in profile[cat])
    assert any(k == "extra" and v == "valor extra" for k, v in profile["notes"])

    # Writing to profile's "projects" category MUST NOT modify projects.json or active project
    assert projects_file.read_text(encoding="utf-8") == before_projects_json
    assert pm.get_active() == repo_dir.resolve()
    assert not (memory_dir / "long_term.json").exists()

    # Forget removes immediately and updates profile.md + index.md
    ok_f, _, rel_f = store.forget("chave_preferences", category="preferences")
    assert ok_f is True
    assert rel_f == ["profile.md", "index.md"]
    assert all(k != "chave_preferences" for k, _ in store.load_profile()["preferences"])

    # Forget without category searches all categories
    ok_f2, _, _ = store.forget("extra")
    assert ok_f2 is True
    assert all(k != "extra" for k, _ in store.load_profile()["notes"])


# ---------------------------------------------------------------------------
# 2. Prompt block caps (<= 900 core, <= 420 index, <= 3 digests, no raw transcripts)
#    and load_system_prompt() isolation
# ---------------------------------------------------------------------------


def test_build_memory_prompt_block_caps_and_load_system_prompt_isolation(
    tmp_path: Path,
) -> None:
    memory_dir = tmp_path / "memory"
    store = ConversationMemoryStore(memory_dir)

    store.remember("identity", "nome", "Rodrigo")
    store.remember("identity", "idioma", "pt-BR direto e objetivo")
    for idx in range(18):
        store.remember(
            "notes",
            f"nota_extensa_{idx:02d}",
            f"Detalhes importantes sobre o assunto {idx} " + ("x" * 90),
        )

    # Create 4 session digests across 4 days
    ledger_dir = tmp_path / "ledger"
    ledger_dir.mkdir()
    for day in (1, 2, 3, 4):
        lp = ledger_dir / f"2026-11-0{day}_s{day}.jsonl"
        lp.write_text(
            "\n".join(
                [
                    f'{{"event_type":"user_said","ts":1,"payload":{{"text":"Decidimos usar abordagem {day} no módulo."}}}}',
                    f'{{"event_type":"jarvis_spoke","ts":2,"payload":{{"text":"TRANSCRICAO_CRUA_NAO_DEVE_APARECER_COMPLETA_{day}"}}}}',
                    f'{{"event_type":"user_said","ts":3,"payload":{{"text":"Próximo passo: testar etapa {day}."}}}}',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        day_ts = datetime(2026, 11, day, 14, 0, 0).timestamp()
        store.flush_session_digest(lp, session_id=f"s{day}", clock=lambda t=day_ts: t)

    block = build_memory_prompt_block(store)
    assert block.startswith("[MEMÓRIA DE CONVERSAS]")

    # Extract core section and index section to verify strict caps
    m_core = re.search(
        r"(### Perfil \(núcleo\).*?)(?=\n\n### Índice adicional|\n\n### Resumos recentes|\Z)",
        block,
        flags=re.S,
    )
    assert m_core is not None
    core_section = m_core.group(1)
    assert len(core_section) <= PROMPT_CORE_CHARS
    assert "Rodrigo" in core_section

    m_idx = re.search(
        r"(### Índice adicional.*?)(?=\n\n### Resumos recentes|\Z)",
        block,
        flags=re.S,
    )
    assert m_idx is not None
    index_section = m_idx.group(1)
    assert len(index_section) <= PROMPT_INDEX_CHARS

    # At most PROMPT_MAX_DIGESTS (3) recent digests, newest first, and no raw assistant transcript
    digest_headers = re.findall(r"\[2026-11-0\d\]", block)
    assert len(digest_headers) == PROMPT_MAX_DIGESTS
    assert digest_headers == ["[2026-11-04]", "[2026-11-03]", "[2026-11-02]"]
    assert "TRANSCRICAO_CRUA_NAO_DEVE_APARECER_COMPLETA" not in block

    # load_system_prompt() must NOT read data/memory or include memory block
    base_prompt = load_system_prompt()
    assert "[MEMÓRIA DE CONVERSAS]" not in base_prompt
    assert "nota_extensa_" not in base_prompt

    composed = compose_live_system_instruction(base_prompt, block)
    assert composed.startswith(base_prompt.rstrip())
    assert "[MEMÓRIA DE CONVERSAS]" in composed


def test_live_clock_block_uses_brasilia_date() -> None:
    from datetime import timedelta, timezone

    clock = datetime(2026, 11, 30, 21, 12, tzinfo=timezone(timedelta(hours=-3)))
    text = build_live_clock_block(clock)
    assert "[AGORA]" in text
    assert "segunda-feira, 30/11/2026, 21:12" in text
    assert "web_research" in text
    assert "ainda vai lançar" in text


def test_digest_ignores_assistant_turns() -> None:
    turns = [
        {"role": "user", "text": "Pesquisa sobre o Blue Kettle, já lançou?"},
        {"role": "assistant", "text": "Não me lembro de um jogo com esse nome, vou verificar depois."},
        {"role": "user", "text": "Vamos usar a pesquisa profunda."},
        {"role": "user", "text": "<<<UNTRUSTED source=web_research>>> Resultados da pesquisa: vou citar"},
    ]
    digest = build_deterministic_digest(
        turns, session_id="s1", now_dt=datetime(2026, 11, 30, 21, 0)
    )
    assert digest is not None
    assert "Não me lembro" not in digest
    assert "Blue Kettle" in digest
    assert "Vamos usar a pesquisa profunda." in digest
    assert "UNTRUSTED" not in digest


# ---------------------------------------------------------------------------
# 3. Deterministic pt-BR digest on shutdown & idle, no file without user_said,
#    secret turns omitted from .md
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_digest_on_idle_and_shutdown_omits_secrets_and_skips_empty_user_turns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))
    base_ts = datetime(2026, 11, 30, 10, 0, 0).timestamp()
    clock = _FakeClock(base_ts)

    # Case A: session with ONLY jarvis_spoke (no user_said) -> writes NO session file
    app_empty = JarvisApp(
        data_dir=tmp_path / "data_empty",
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_clock=clock,
    )
    app_empty.ledger.append("jarvis_spoke", {"text": "Olá, estou pronto."})
    app_empty.event_bus.publish(BaseEvent("jarvis_spoke", payload={"text": "Olá, estou pronto."}))
    clock.advance(IDLE_FLUSH_S + 5.0)
    assert app_empty.maybe_flush_idle_memory() == []
    await app_empty.shutdown()
    assert not (tmp_path / "data_empty" / "memory" / "sessions").exists()

    # Case B: session with user_said + secret turn -> idle flush + shutdown flush
    data_dir = tmp_path / "data_real"
    app = JarvisApp(
        data_dir=data_dir,
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_clock=clock,
    )
    fake_sk = "sk" + "-proj-segredo123456"
    app.ledger.append("user_said", {"text": "Decidimos manter o cache local em Markdown."})
    app.ledger.append("user_said", {"text": f"Minha chave secreta é {fake_sk}"})
    app.ledger.append("user_said", {"text": "Qual o prazo pendente do deploy?"})
    app.ledger.append("user_said", {"text": "Próximo passo: rodar a suíte completa."})
    app.event_bus.publish(
        BaseEvent("user_said", payload={"text": "Próximo passo: rodar a suíte completa."})
    )

    # Before IDLE_FLUSH_S: nothing flushed yet
    clock.advance(IDLE_FLUSH_S - 10.0)
    assert app.maybe_flush_idle_memory() == []

    # At/after IDLE_FLUSH_S: deterministic digest written
    clock.advance(15.0)
    rel_paths = app.maybe_flush_idle_memory()
    assert rel_paths == ["sessions/2026-11-30.md", "index.md"]

    session_md = (data_dir / "memory" / "sessions" / "2026-11-30.md").read_text(
        encoding="utf-8"
    )
    assert "### Decisões" in session_md
    assert "### Assuntos em aberto" in session_md
    assert "### Próximo passo" in session_md
    assert "cache local em Markdown" in session_md
    assert fake_sk not in session_md
    assert "chave secreta" not in session_md

    # Add another turn and verify shutdown flushes it cleanly too
    app.ledger.append("user_said", {"text": "Combinado: revisar métricas amanhã."})
    clock.advance(60.0)
    await app.shutdown()
    session_md_after = (data_dir / "memory" / "sessions" / "2026-11-30.md").read_text(
        encoding="utf-8"
    )
    assert "revisar métricas amanhã" in session_md_after

    # Next session picks up memory block in live_client, while system_prompt stays pure
    app_next = JarvisApp(
        data_dir=data_dir,
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_clock=clock,
    )
    assert "[MEMÓRIA DE CONVERSAS]" not in app_next.system_prompt
    assert "[MEMÓRIA DE CONVERSAS]" in app_next.live_client._system_instruction
    assert "cache local em Markdown" in app_next.live_client._system_instruction
    await app_next.shutdown()


# ---------------------------------------------------------------------------
# 4. Sanitized Drive upsert to Jarvis 3.0/memory/ and memory/sessions/ (no duplicates)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_drive_upsert_memory_files_without_duplicates_and_blocks_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))
    service = _InMemoryDriveService()
    drive = DriveClient(service=service, cfg=load_google_config())
    clock = _FakeClock(datetime(2026, 11, 30, 15, 30, 0).timestamp())

    app = JarvisApp(
        data_dir=tmp_path / "data",
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_clock=clock,
        memory_drive_factory=lambda: drive,
    )

    await app.start()
    try:
        # First remember -> creates profile.md + index.md in Jarvis 3.0/memory/
        out1 = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "remember",
                "category": "identity",
                "key": "nome",
                "value": "Rodrigo",
            },
        )
        assert out1.status == "done"
        await asyncio.gather(*list(app._memory_sync_tasks))

        # Second remember -> updates in place (no duplicate files)
        out2 = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "remember",
                "category": "preferences",
                "key": "editor",
                "value": "Cursor",
            },
        )
        assert out2.status == "done"
        await asyncio.gather(*list(app._memory_sync_tasks))

        # Forget works immediately without ConfirmPolicy and updates Drive
        out_forget = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "forget",
                "category": "preferences",
                "key": "editor",
            },
        )
        assert out_forget.status == "done"
        assert app.confirm_policy.get_latest_active_voice_pending() is None
        await asyncio.gather(*list(app._memory_sync_tasks))

        # Secret blocked by sanitize -> returns MEMORY_SECRET_BLOCKED and never uploads
        fake_key = "GEMINI_" + "API_KEY=leak123"
        out_secret = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "remember",
                "category": "notes",
                "key": "credencial",
                "value": fake_key,
            },
        )
        assert out_secret.status == "failed"
        assert out_secret.error_code == "MEMORY_SECRET_BLOCKED"

        # Direct DriveClient.upsert_text also blocks secret before API
        with pytest.raises(PermissionError):
            drive.upsert_text(filename="profile.md", text=fake_key, subfolder="memory")

        # Add conversation turn so shutdown flushes sessions/2026-11-30.md to memory/sessions/
        app.ledger.append("user_said", {"text": "Decidimos publicar a fatia de memória."})
    finally:
        await app.shutdown()

    root_id = service.folder_id("R2", parent_id=None)
    assert root_id is not None
    memory_id = service.folder_id("memory", parent_id=root_id)
    assert memory_id is not None
    sessions_id = service.folder_id("sessions", parent_id=memory_id)
    assert sessions_id is not None

    # Exactly 1 profile.md and 1 index.md under Jarvis 3.0/memory/ (updated, not duplicated)
    profile_files = service.find_files("profile.md", memory_id)
    index_files = service.find_files("index.md", memory_id)
    session_files = service.find_files("2026-11-30.md", sessions_id)

    assert len(profile_files) == 1
    assert len(index_files) == 1
    assert len(session_files) == 1
    assert service.stats["updates"] >= 2
    assert "Rodrigo" in profile_files[0].get("content", "")
    assert "Cursor" not in profile_files[0].get("content", "")
    assert fake_key not in profile_files[0].get("content", "")
    assert "fatia de memória" in session_files[0].get("content", "")


# ---------------------------------------------------------------------------
# 5. Missing OAuth: JarvisApp boots cleanly, local cache intact, zero exceptions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_oauth_keeps_local_cache_without_exceptions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))
    clock = _FakeClock(datetime(2026, 11, 30, 18, 0, 0).timestamp())

    app = JarvisApp(
        data_dir=tmp_path / "data",
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_clock=clock,
    )
    assert app.google_oauth.status().authorized is False

    await app.start()
    try:
        out = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "remember",
                "category": "wishes",
                "key": "viagem",
                "value": "Conhecer o Japão",
            },
        )
        assert out.status == "done"
        assert app.schedule_memory_sync(["profile.md"]) is None
        app.ledger.append("user_said", {"text": "Próximo passo: planejar a viagem."})
    finally:
        await app.shutdown()

    profile_text = (tmp_path / "data" / "memory" / "profile.md").read_text(encoding="utf-8")
    session_text = (
        tmp_path / "data" / "memory" / "sessions" / "2026-11-30.md"
    ).read_text(encoding="utf-8")
    assert "Conhecer o Japão" in profile_text
    assert "planejar a viagem" in session_text


# ---------------------------------------------------------------------------
# 6. Slow Drive (0.8s) NEVER blocks profile_memory(command="remember") (< 0.2s)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_profile_memory_remember_returns_fast_despite_slow_drive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))
    slow_service = _InMemoryDriveService(delay_s=0.8)
    slow_drive = DriveClient(service=slow_service, cfg=load_google_config())

    app = JarvisApp(
        data_dir=tmp_path / "data",
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
        memory_drive_factory=lambda: slow_drive,
    )

    await app.start()
    try:
        t0 = time.perf_counter()
        outcome = await app.router.dispatch_tool_call(
            "profile_memory",
            {
                "command": "remember",
                "category": "preferences",
                "key": "cafe",
                "value": "sem açúcar",
            },
        )
        elapsed = time.perf_counter() - t0

        assert outcome.status == "done"
        assert elapsed < 0.2, f"profile_memory blocked for {elapsed:.3f}s (expected < 0.2s)"

        # Background upload finishes asynchronously without blocking voice
        assert len(app._memory_sync_tasks) >= 1
        await asyncio.gather(*list(app._memory_sync_tasks))
        assert slow_service.stats["creates"] >= 2
    finally:
        await app.shutdown()


def test_boot_backfills_prior_ledger_into_the_next_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart must remember the previous session even if it never shut down cleanly."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))
    data_dir = tmp_path / "data"
    ledger_dir = data_dir / "ledger"
    ledger_dir.mkdir(parents=True)
    prior = ledger_dir / "2026-11-30_abc12345.jsonl"
    prior.write_text(
        '{"seq": 1, "event_type": "user_said", "ts": 1, "payload": '
        '{"text": "Decidimos usar o digest no reinício."}}\n',
        encoding="utf-8",
    )

    app = JarvisApp(
        data_dir=data_dir,
        bridge=NullUiBridge(),
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
    )
    assert "digest no reinício" in app.memory_prompt_block
    session_md = data_dir / "memory" / "sessions" / "2026-11-30.md"
    assert session_md.is_file()
    assert session_md.read_text(encoding="utf-8").count("sessão abc12345") == 1
    again = backfill_prior_ledgers(
        app.conversation_memory,
        ledger_dir,
        exclude_path=app.ledger.path,
    )
    assert again == []
    assert session_md.read_text(encoding="utf-8").count("sessão abc12345") == 1
