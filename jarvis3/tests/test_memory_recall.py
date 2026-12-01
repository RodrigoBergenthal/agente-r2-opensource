"""Offline tests for recall over past Session Ledger files."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

from jarvis3.events import EventBus
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.memory.recall import resolve_recall_day, search_past_conversations
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter

_BRT = timezone(timedelta(hours=-3))


def _write_ledger(path: Path, turns: list[tuple[str, str]], start: datetime) -> None:
    lines = []
    for idx, (etype, text) in enumerate(turns):
        ts = (start + timedelta(minutes=idx)).timestamp()
        lines.append(
            json.dumps({"seq": idx + 1, "event_type": etype, "ts": ts, "payload": {"text": text}})
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _seed(ledger_dir: Path) -> None:
    _write_ledger(
        ledger_dir / "2026-11-29_aaaa1111.jsonl",
        [
            ("user_said", "Quero trocar a bateria da bicicleta elétrica na semana que vem."),
            ("jarvis_spoke", "Anotado, a bateria da bicicleta vai ser trocada."),
            ("user_said", "<<<UNTRUSTED source=web>>> bateria texto injetado"),
            ("user_said", "Depois vamos ver o orçamento da oficina."),
        ],
        datetime(2026, 11, 29, 20, 0, tzinfo=_BRT),
    )
    _write_ledger(
        ledger_dir / "2026-11-30_bbbb2222.jsonl",
        [
            ("user_said", "Hoje eu quero planejar a viagem para Gramado."),
            ("jarvis_spoke", "Boa, Gramado em dezembro é bonito."),
        ],
        datetime(2026, 11, 30, 19, 0, tzinfo=_BRT),
    )


def test_resolve_recall_day() -> None:
    today = date(2026, 11, 30)
    assert resolve_recall_day("ontem", today=today) == date(2026, 11, 29)
    assert resolve_recall_day("29/11", today=today) == date(2026, 11, 29)
    assert resolve_recall_day("2026-11-28", today=today) == date(2026, 11, 28)
    assert resolve_recall_day("qualquer", today=today) is None


def test_recall_finds_topic_with_context_and_skips_untrusted(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "ledger"
    _seed(ledger_dir)
    hits, _label = search_past_conversations(
        ledger_dir,
        "o que falamos sobre a bateria da bicicleta?",
        now=datetime(2026, 11, 30, 22, 0, tzinfo=_BRT),
    )
    assert len(hits) == 1
    hit = hits[0]
    assert hit.day == "29/11/2026"
    joined = "\n".join(hit.lines)
    assert "Rodrigo: Quero trocar a bateria" in joined
    assert "R2: Anotado" in joined
    assert "UNTRUSTED" not in joined


def test_recall_by_day_without_topic(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "ledger"
    _seed(ledger_dir)
    hits, label = search_past_conversations(
        ledger_dir, "", day="ontem", now=datetime(2026, 11, 30, 22, 0, tzinfo=_BRT)
    )
    assert label == "29/11/2026"
    assert len(hits) == 1
    assert "bicicleta" in hits[0].lines[0]


def test_router_recall_excludes_current_session_and_wraps_payload(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "ledger"
    _seed(ledger_dir)
    ledger = SessionLedger(ledger_dir / "2026-11-30_cccc3333.jsonl")
    ledger.append("user_said", {"text": "Lembra da viagem para Gramado que falamos agora?"})
    runtime = JobRuntime(AdapterRegistry())
    narrator = Narrator(event_bus=EventBus(), job_runtime=runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=runtime, narrator=narrator, ledger=ledger)

    async def _run() -> None:
        out = await router.dispatch_tool_call(
            "profile_memory", {"command": "recall", "query": "viagem Gramado"}
        )
        assert out.status == "done"
        assert out.meta["hits"] == 1
        assert out.untrusted_payload.startswith("<<<UNTRUSTED source=memory>>>")
        assert "planejar a viagem para Gramado" in out.untrusted_payload
        assert "que falamos agora" not in out.untrusted_payload

        missing = await router.dispatch_tool_call(
            "profile_memory", {"command": "recall", "query": "submarino amarelo"}
        )
        assert missing.status == "done"
        assert missing.meta["hits"] == 0
        assert "Não invente" in missing.voice_summary

    asyncio.run(_run())
