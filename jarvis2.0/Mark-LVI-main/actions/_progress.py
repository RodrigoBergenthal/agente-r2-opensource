"""Shared progress updates for long tools (log + optional spoken ack)."""
from __future__ import annotations

import time

_last_speak_at = 0.0
_MIN_SPEAK_GAP = 10.0


def progress(player, msg: str, *, speak: bool = False) -> None:
    text = " ".join(str(msg or "").split())
    if not text:
        return
    print(f"[Progress] {text}")
    if player is None:
        return
    report = getattr(player, "report_progress", None)
    if callable(report):
        try:
            report(text, speak=speak)
            return
        except TypeError:
            # Older signature without speak=
            try:
                report(text)
                return
            except Exception as exc:
                print(f"[Progress] report_progress failed: {exc}")
        except Exception as exc:
            print(f"[Progress] report_progress failed: {exc}")
    write_log = getattr(player, "write_log", None)
    if callable(write_log):
        try:
            write_log(f"… {text}")
        except Exception:
            pass
    if speak:
        global _last_speak_at
        now = time.monotonic()
        if now - _last_speak_at < _MIN_SPEAK_GAP:
            return
        say = getattr(player, "request_say", None)
        if callable(say):
            try:
                say(
                    "Tell the user briefly, in one short sentence, without greeting: "
                    f"{text}"
                )
                _last_speak_at = now
            except Exception as exc:
                print(f"[Progress] request_say failed: {exc}")
