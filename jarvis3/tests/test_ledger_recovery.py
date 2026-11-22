"""Tests for Jarvis 3.0 append-only Session Ledger and deterministic recovery."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

from jarvis3.ledger import (
    EventType,
    LedgerEvent,
    LedgerState,
    SessionLedger,
    build_recovery_block,
    build_resume_phrase,
)


def _assert_single_sentence(phrase: str) -> None:
    assert phrase.strip()
    assert "\n" not in phrase
    # Should end with sentence punctuation and not contain multiple sentences.
    assert phrase[-1] in ".?!"
    body = phrase[:-1]
    assert ". " not in body
    assert "? " not in body
    assert "! " not in body


def test_append_only_and_reload_new_instance(tmp_path: Path) -> None:
    ledger_path = tmp_path / "nested" / "ledger" / "2026-11-21_sess1.jsonl"
    ledger = SessionLedger(ledger_path)

    ev1 = ledger.append(
        EventType.PROJECT_CHANGED,
        {"project": "Jarvis 3.0 — Núcleo B"},
    )
    ev2 = ledger.append(
        EventType.USER_SAID,
        {"text": "Atenção: ação com cedilha e acentuação!", "turn_id": "t1", "mode": "foreman"},
    )
    ev3 = ledger.append(
        EventType.JARVIS_SPOKE,
        {"text": "Entendido, vou verificar agora.", "turn_id": "t1", "interrupted": False},
    )

    assert [ev1.seq, ev2.seq, ev3.seq] == [1, 2, 3]
    assert ledger_path.exists()

    # Reload in a brand new instance and continue appending.
    reloaded = SessionLedger(ledger_path)
    events = reloaded.read_all()
    assert len(events) == 3
    assert events[1].payload["text"] == "Atenção: ação com cedilha e acentuação!"

    ev4 = reloaded.append(EventType.DISCONNECT, {"reason": "stall"})
    assert ev4.seq == 4

    state = reloaded.project_state()
    assert state.active_project == "Jarvis 3.0 — Núcleo B"
    assert state.last_disconnect_reason == "stall"
    assert state.awaiting_speak is False
    assert len(state.turns) == 2


def test_critical_events_trigger_fsync(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "fsync.jsonl")
    with patch("jarvis3.ledger.store.os.fsync") as mock_fsync:
        ledger.append(EventType.USER_SAID, {"text": "oi"})
        assert mock_fsync.call_count == 0

        ledger.append(
            EventType.JOB_STARTED,
            {"job_id": "j1", "adapter": "code_agent", "intent": "refatorar"},
        )
        assert mock_fsync.call_count == 1

        ledger.append(EventType.DISCONNECT, {"reason": "network"})
        assert mock_fsync.call_count == 2

        ledger.append(EventType.RECONNECT, {"resumed_handle": False, "restored_from_ledger": True})
        assert mock_fsync.call_count == 3


def test_crash_tolerance_with_truncated_last_line(tmp_path: Path) -> None:
    ledger_path = tmp_path / "crash.jsonl"
    ledger = SessionLedger(ledger_path)
    ledger.append(EventType.USER_SAID, {"text": "Roda os testes", "turn_id": "t1"})
    ledger.append(
        EventType.JOB_STARTED,
        {"job_id": "job-1", "adapter": "code_agent", "intent": "rodar testes"},
    )

    # Simulate abrupt crash leaving a truncated JSON line at EOF.
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write('{"seq": 3, "event_type": "job_progress", "ts": 12345.0, "payload": {"job_id": "jo')

    recovered = SessionLedger(ledger_path)
    events = recovered.read_all()
    assert len(events) == 2
    assert events[-1].seq == 2

    # Appending after recovery continues cleanly from seq 3.
    ev3 = recovered.append(
        EventType.JOB_DONE,
        {"job_id": "job-1", "outcome_status": "done", "short_summary": "Tudo verde"},
    )
    assert ev3.seq == 3

    state = recovered.project_state()
    assert state.jobs["job-1"].status == "done"
    assert state.jobs["job-1"].short_summary == "Tudo verde"


def test_multiple_simultaneous_jobs_and_progress(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "multi_jobs.jsonl")
    ledger.append(
        EventType.JOB_STARTED,
        {
            "job_id": "j-code",
            "adapter": "code_agent",
            "intent": "editar parser",
            "workspace_id": "repo-a",
        },
    )
    ledger.append(
        EventType.JOB_STARTED,
        {
            "job_id": "j-web",
            "adapter": "web_research",
            "intent": "pesquisar benchmark",
            "workspace_id": "global",
        },
    )
    ledger.append(
        EventType.JOB_PROGRESS,
        {"job_id": "j-code", "phase": "rodando pytest", "summary": "3 de 5 arquivos"},
    )
    ledger.append(
        EventType.JOB_DONE,
        {
            "job_id": "j-web",
            "outcome_status": "done",
            "short_summary": "Comparativo concluído",
            "announced": False,
        },
    )

    state = ledger.project_state()
    assert len(state.jobs) == 2

    running = state.running_jobs()
    assert [j.job_id for j in running] == ["j-code"]
    assert running[0].phase == "rodando pytest"

    unannounced = state.unannounced_terminal_jobs()
    assert [j.job_id for j in unannounced] == ["j-web"]
    assert state.awaiting_speak is True


def test_awaiting_speak_and_mark_job_announced(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "nudge.jsonl")
    ledger.append(EventType.USER_SAID, {"text": "Faz o build", "turn_id": "t1"})
    assert ledger.project_state().awaiting_speak is True

    ledger.append(EventType.JARVIS_SPOKE, {"text": "Iniciei o build.", "turn_id": "t1"})
    assert ledger.project_state().awaiting_speak is False

    ledger.append(
        EventType.JOB_STARTED,
        {"job_id": "j-build", "adapter": "build_app", "intent": "compilar app"},
    )
    ledger.append(
        EventType.JOB_FAILED,
        {
            "job_id": "j-build",
            "outcome_status": "failed",
            "short_summary": "Erro de lint no módulo X",
            "announced": False,
        },
    )

    state_before = ledger.project_state()
    assert state_before.awaiting_speak is True
    assert [j.job_id for j in state_before.unannounced_terminal_jobs()] == ["j-build"]

    # Marking job announced clears pending nudge deterministically across reloads.
    ledger.mark_job_announced("j-build")
    reloaded_state = SessionLedger(tmp_path / "nudge.jsonl").project_state()
    assert reloaded_state.unannounced_terminal_jobs() == []
    assert reloaded_state.awaiting_speak is False


def test_jarvis_spoke_with_announced_job_ids_clears_nudge(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "spoke_announce.jsonl")
    ledger.append(
        EventType.JOB_STARTED,
        {"job_id": "j1", "adapter": "code_agent", "intent": "revisar diff"},
    )
    ledger.append(
        EventType.JOB_DONE,
        {"job_id": "j1", "outcome_status": "done", "short_summary": "Diff ok"},
    )
    assert len(ledger.project_state().unannounced_terminal_jobs()) == 1

    ledger.append(
        EventType.JARVIS_SPOKE,
        {"text": "A revisão do diff terminou.", "turn_id": "t2", "announced_job_ids": ["j1"]},
    )
    state = ledger.project_state()
    assert state.unannounced_terminal_jobs() == []
    assert state.awaiting_speak is False


def test_awaiting_user_confirm_and_ask_flows(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "confirm.jsonl")
    ledger.append(
        EventType.JOB_STARTED,
        {"job_id": "j-edit", "adapter": "code_agent", "intent": "editar config"},
    )
    ledger.append(
        EventType.CONFIRM_REQUESTED,
        {"job_id": "j-edit", "level": 1, "summary": "editar o arquivo settings.yaml"},
    )

    state = ledger.project_state()
    assert state.awaiting_user is True
    assert state.pending_confirm_job_id == "j-edit"
    assert state.pending_confirm_summary == "editar o arquivo settings.yaml"

    ledger.append(
        EventType.CONFIRM_RESOLVED,
        {"job_id": "j-edit", "level": 1, "approved": True},
    )
    state_resolved = ledger.project_state()
    assert state_resolved.awaiting_user is False
    assert state_resolved.pending_confirm_job_id == ""
    assert state_resolved.jobs["j-edit"].status == "running"

    # Now test outcome_status == "ask" on job_done.
    ledger.append(
        EventType.JOB_DONE,
        {
            "job_id": "j-edit",
            "outcome_status": "ask",
            "short_summary": "Qual branch usar?",
            "announced": True,
        },
    )
    assert ledger.project_state().awaiting_user is True

    ledger.append(EventType.USER_SAID, {"text": "Usa a main", "turn_id": "t3"})
    assert ledger.project_state().awaiting_user is False


def test_disconnect_reconnect_and_turn_window(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "turns.jsonl")
    for idx in range(5):
        ledger.append(EventType.USER_SAID, {"text": f"Pergunta {idx}", "turn_id": f"u{idx}"})
        ledger.append(EventType.JARVIS_SPOKE, {"text": f"Resposta {idx}", "turn_id": f"u{idx}"})

    ledger.append(EventType.DISCONNECT, {"reason": "server_close"})
    ledger.append(EventType.RECONNECT, {"resumed_handle": False, "restored_from_ledger": True})
    ledger.append(EventType.DISCONNECT, {"reason": "quota"})
    ledger.append(EventType.RECONNECT, {"resumed_handle": True, "restored_from_ledger": False})

    state = ledger.project_state()
    assert len(state.turns) == 6
    assert state.turns[0]["text"] == "Pergunta 2"
    assert state.turns[-1]["text"] == "Resposta 4"
    assert state.last_disconnect_reason == "quota"
    assert state.reconnect_count == 2


def test_build_recovery_block_respects_1200_char_limit(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "recovery.jsonl")
    ledger.append(EventType.PROJECT_CHANGED, {"project": "Jarvis 3.0"})
    for idx in range(8):
        ledger.append(
            EventType.JOB_STARTED,
            {
                "job_id": f"job-{idx}",
                "adapter": "code_agent",
                "intent": f"executar tarefa muito longa numero {idx} no repositorio principal",
                "workspace_id": f"workspace-{idx}",
            },
        )
        if idx % 2 == 0:
            ledger.append(
                EventType.JOB_DONE,
                {
                    "job_id": f"job-{idx}",
                    "outcome_status": "done",
                    "short_summary": "Resumo detalhado " + ("x" * 120),
                    "announced": False,
                },
            )
    for idx in range(6):
        ledger.append(
            EventType.USER_SAID,
            {"text": f"Turno longo do usuario {idx}: " + ("abc " * 60), "turn_id": f"t{idx}"},
        )
        ledger.append(
            EventType.JARVIS_SPOKE,
            {"text": f"Resposta longa do Jarvis {idx}: " + ("def " * 60), "turn_id": f"t{idx}"},
        )

    state = ledger.project_state()
    block = build_recovery_block(state, max_chars=1200)
    assert block.startswith("[SESSION RECOVERY]")
    assert "Projeto ativo: Jarvis 3.0" in block
    assert len(block) < 1200

    # Deterministic output on repeated calls.
    assert build_recovery_block(state, max_chars=1200) == block

    # Also respects tighter budgets.
    tight = build_recovery_block(state, max_chars=300)
    assert len(tight) < 300
    assert tight.startswith("[SESSION RECOVERY]")


def test_build_resume_phrase_all_scenarios_and_priority(tmp_path: Path) -> None:
    # 1. Idle
    idle_state = LedgerState()
    idle_phrase = build_resume_phrase(idle_state)
    _assert_single_sentence(idle_phrase)
    assert "pode continuar" in idle_phrase.lower()

    # 2. awaiting_speak from user turn only
    ledger_speak = SessionLedger(tmp_path / "p_speak.jsonl")
    ledger_speak.append(EventType.USER_SAID, {"text": "Qual a capital da França?", "turn_id": "t1"})
    speak_phrase = build_resume_phrase(ledger_speak.project_state())
    _assert_single_sentence(speak_phrase)
    assert "antes de eu responder" in speak_phrase.lower()

    # 3. Running jobs (takes precedence over awaiting_speak from user turn)
    ledger_run = SessionLedger(tmp_path / "p_run.jsonl")
    ledger_run.append(EventType.USER_SAID, {"text": "Pesquisa sobre Gemini Live", "turn_id": "t1"})
    ledger_run.append(
        EventType.JOB_STARTED,
        {"job_id": "j1", "adapter": "web_research", "intent": "pesquisa Gemini Live"},
    )
    run_phrase = build_resume_phrase(ledger_run.project_state())
    _assert_single_sentence(run_phrase)
    assert "continua rodando em segundo plano" in run_phrase.lower()

    # Multiple running jobs
    ledger_run.append(
        EventType.JOB_STARTED,
        {"job_id": "j2", "adapter": "code_agent", "intent": "rodar testes"},
    )
    multi_run_phrase = build_resume_phrase(ledger_run.project_state())
    _assert_single_sentence(multi_run_phrase)
    assert "2 jobs continuam rodando" in multi_run_phrase.lower()

    # 4. Awaiting user confirmation (takes precedence over running jobs)
    ledger_run.append(
        EventType.CONFIRM_REQUESTED,
        {"job_id": "j2", "level": 1, "summary": "editar o arquivo principal"},
    )
    confirm_phrase = build_resume_phrase(ledger_run.project_state())
    _assert_single_sentence(confirm_phrase)
    assert "confirmação" in confirm_phrase.lower()
    assert "editar o arquivo principal" in confirm_phrase.lower()

    # 5. Unannounced terminal job (highest priority over confirmation & running)
    ledger_run.append(
        EventType.JOB_DONE,
        {"job_id": "j1", "outcome_status": "done", "short_summary": "Resumo pronto"},
    )
    done_phrase = build_resume_phrase(ledger_run.project_state())
    _assert_single_sentence(done_phrase)
    assert "terminou enquanto a conexão caiu" in done_phrase.lower()

    # 6. Unannounced failed job
    ledger_fail = SessionLedger(tmp_path / "p_fail.jsonl")
    ledger_fail.append(
        EventType.JOB_STARTED,
        {"job_id": "jf", "adapter": "code_agent", "intent": "compilar modulo"},
    )
    ledger_fail.append(
        EventType.JOB_FAILED,
        {"job_id": "jf", "outcome_status": "failed", "short_summary": "Erro"},
    )
    fail_phrase = build_resume_phrase(ledger_fail.project_state())
    _assert_single_sentence(fail_phrase)
    assert "falhou enquanto a conexão caiu" in fail_phrase.lower()


def test_thread_safe_concurrent_appends(tmp_path: Path) -> None:
    ledger = SessionLedger(tmp_path / "concurrent.jsonl")
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for i in range(25):
                ledger.append(
                    EventType.JOB_PROGRESS,
                    {"job_id": f"w-{worker_id}", "phase": f"step-{i}"},
                )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    events = ledger.read_all()
    assert len(events) == 100
    assert [ev.seq for ev in events] == list(range(1, 101))


def test_ledger_event_roundtrip() -> None:
    ev = LedgerEvent(seq=7, event_type="user_said", ts=1700000000.5, payload={"text": "Olá"})
    assert LedgerEvent.from_dict(ev.to_dict()) == ev
