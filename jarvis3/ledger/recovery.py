"""Deterministic post-reconnect context recovery and resume phrasing."""

from __future__ import annotations

from jarvis3.ledger.models import JobLedgerRecord, LedgerState


def _compact_text(text: str, limit: int) -> str:
    """Collapse whitespace and bound a single field without regexes."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    return cleaned[: limit - 3].rstrip() + "..."


def _job_label(job: JobLedgerRecord) -> str:
    """Human-friendly short label for a job in pt-BR."""
    if job.intent:
        return _compact_text(job.intent, 48)
    if job.adapter:
        return _compact_text(job.adapter, 32)
    return job.job_id


def build_recovery_block(state: LedgerState, max_chars: int = 1200) -> str:
    """Build a compact deterministic [SESSION RECOVERY] block under max_chars."""
    if max_chars <= 0:
        return ""

    lines: list[str] = ["[SESSION RECOVERY]"]
    project = state.active_project or "nenhum"
    lines.append(f"Projeto ativo: {_compact_text(project, 80)}")

    if state.last_disconnect_reason or state.reconnect_count:
        reason = state.last_disconnect_reason or "desconhecido"
        lines.append(
            f"Conexao: reconnects={state.reconnect_count}, ultimo_motivo={_compact_text(reason, 40)}"
        )

    running = state.running_jobs()
    if running:
        lines.append("Jobs rodando:")
        for job in running:
            detail = f" ({_compact_text(job.phase, 40)})" if job.phase else ""
            ws = f" [{_compact_text(job.workspace_id, 30)}]" if job.workspace_id else ""
            lines.append(f"- {job.job_id} [{job.adapter}] {_job_label(job)}{ws}{detail}")

    unannounced = state.unannounced_terminal_jobs()
    if unannounced:
        lines.append("Jobs concluidos nao anunciados:")
        for job in unannounced:
            summary = f": {_compact_text(job.short_summary, 80)}" if job.short_summary else ""
            lines.append(f"- {job.job_id} ({job.status}) {_job_label(job)}{summary}")

    pending_parts: list[str] = []
    if state.awaiting_speak:
        pending_parts.append("awaiting_speak=true")
    if state.awaiting_user:
        pending_parts.append("awaiting_user=true")
    if state.pending_confirm_job_id:
        confirm_desc = (
            f" ({_compact_text(state.pending_confirm_summary, 60)})"
            if state.pending_confirm_summary
            else ""
        )
        pending_parts.append(f"confirm_job={state.pending_confirm_job_id}{confirm_desc}")
    if pending_parts:
        lines.append("Pendencias: " + ", ".join(pending_parts))

    if state.turns:
        lines.append("Ultimos turnos:")
        for turn in state.turns[-6:]:
            role = "Usuario" if turn.get("role") == "user" else "Jarvis"
            text = _compact_text(str(turn.get("text", "")), 120)
            if text:
                lines.append(f"- {role}: {text}")

    # Assemble while guaranteeing strict adherence to max_chars.
    result = "\n".join(lines)
    if len(result) < max_chars:
        return result

    # Progressively drop oldest turns first if we exceed the budget.
    if state.turns:
        header_idx = lines.index("Ultimos turnos:")
        base_lines = lines[:header_idx]
        turn_lines = lines[header_idx + 1 :]
        while turn_lines:
            candidate = "\n".join(base_lines + ["Ultimos turnos:"] + turn_lines)
            if len(candidate) < max_chars:
                return candidate
            turn_lines.pop(0)
        result = "\n".join(base_lines)
        if len(result) < max_chars:
            return result

    if max_chars <= 4:
        return result[:max_chars]
    return result[: max_chars - 4].rstrip() + "..."


def build_resume_phrase(state: LedgerState) -> str:
    """Return exactly one short, state-aware pt-BR resume sentence."""
    # Priority 1: Unannounced terminal jobs (done/failed/cancelled).
    unannounced = state.unannounced_terminal_jobs()
    if unannounced:
        if len(unannounced) == 1:
            job = unannounced[0]
            label = _job_label(job)
            if job.status.lower() == "failed":
                return (
                    f"Reconectei — o job {label} falhou enquanto a conexão caiu; "
                    "quer os detalhes?"
                )
            if job.status.lower() == "cancelled":
                return (
                    f"Reconectei — o job {label} foi cancelado enquanto a conexão caiu; "
                    "quer retomar?"
                )
            return (
                f"Reconectei — o job {label} terminou enquanto a conexão caiu; "
                "quer o resumo?"
            )
        return (
            f"Reconectei — {len(unannounced)} jobs terminaram enquanto a conexão caiu; "
            "quer o resumo?"
        )

    # Priority 2: Awaiting user confirmation or answer.
    if state.awaiting_user:
        if state.pending_confirm_job_id:
            if state.pending_confirm_summary:
                summary = _compact_text(state.pending_confirm_summary, 70).rstrip(".")
                return (
                    f"Reconectei — ainda estou aguardando sua confirmação para {summary}."
                )
            return (
                "Reconectei — ainda estou aguardando sua confirmação para continuar a ação pendente."
            )
        return "Reconectei — ainda estou aguardando sua resposta para continuar."

    # Priority 3: Jobs still running in background.
    running = state.running_jobs()
    if running:
        if len(running) == 1:
            label = _job_label(running[0])
            return f"Reconectei; o job {label} continua rodando em segundo plano."
        return f"Reconectei; {len(running)} jobs continuam rodando em segundo plano."

    # Priority 4: Dropped before replying to the user's last turn.
    if state.awaiting_speak:
        return (
            "Reconectei — a conexão caiu antes de eu responder sua última fala; "
            "pode continuar ou quer que eu responda agora?"
        )

    # Priority 5: Idle session.
    return "Reconectei, pode continuar."
