"""OpenCLAW — eyes and hands for one window.

JARVIS keeps the conversation and chooses the action. This module does not
guess a pixel. It reads the Windows UI Automation tree, clicks the named
control, and writes text into it. A plain edit gets its value set directly.
A RichText, document, or browser surface is focused and filled from the
clipboard, because keystrokes land in the wrong place there.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from core.appidentity import fold
from core import outcome

_INTERACTIVE = {
    "Button", "Edit", "Document", "Hyperlink", "CheckBox", "RadioButton",
    "ComboBox", "ListItem", "MenuItem", "TabItem", "SplitButton",
}
_RICH_CLASS = (
    "richedit",
    "chrome_renderwidgethosthwnd",
    "mozillawindowclass",
    "internet explorer_server",
)
_SKIP_TITLE = {"program manager", "windows input experience"}
_WALK_DEPTH = 24
_WALK_SECONDS = 8.0


@dataclass
class Control:
    name: str
    control_type: str
    automation_id: str
    class_name: str
    wrapper: object

    def label(self) -> str:
        title = self.name or self.automation_id or "(unnamed)"
        return f"{self.control_type} {title}"


def _rich(control: Control) -> bool:
    kind = control.control_type.casefold()
    klass = control.class_name.casefold()
    if kind == "document":
        return True
    return any(token in klass for token in _RICH_CLASS)


def _score(control: Control, query: str) -> int:
    needle = fold(query)
    if len(needle) < 2:
        return -1
    name = fold(control.name)
    auto = fold(control.automation_id)
    kind = fold(control.control_type)
    if name == needle or auto == needle:
        return 100
    points = 0
    if name and (needle in name or name in needle) and len(name) >= 3:
        points = max(points, 70 + min(len(name), 20))
    if auto and (needle in auto or auto in needle) and len(auto) >= 3:
        points = max(points, 65)
    words = [fold(word) for word in query.split() if len(fold(word)) >= 3]
    if words and name:
        hits = sum(1 for word in words if word in name or name in word)
        if hits:
            points = max(points, 40 + hits * 10)
    if kind and kind == needle:
        points = max(points, 40)
    return points


def _pick(controls: list[Control], query: str) -> tuple[Control | None, list[Control]]:
    ranked = [( _score(control, query), control) for control in controls]
    ranked = [(score, control) for score, control in ranked if score >= 40]
    if not ranked:
        return None, []
    ranked.sort(key=lambda item: item[0], reverse=True)
    best = ranked[0][0]
    tied = [control for score, control in ranked if score == best]
    if len(tied) == 1:
        return tied[0], tied
    return None, tied


def _windows():
    from pywinauto import Desktop

    found = []
    for wrapper in Desktop(backend="uia").windows():
        try:
            title = (wrapper.window_text() or "").strip()
        except Exception:
            continue
        if not title or title.casefold() in _SKIP_TITLE or fold(title) in {"barradetarefas", "taskbar"}:
            continue
        if title.upper().startswith("JARVIS"):
            continue
        try:
            if not wrapper.is_visible():
                continue
        except Exception:
            pass
        found.append((title, wrapper))
    return found


def _match_windows(query: str) -> list[tuple[str, object]]:
    rows = _windows()
    needle = fold(query)
    if not needle:
        return rows
    exact = [row for row in rows if fold(row[0]) == needle]
    if exact:
        return exact
    return [row for row in rows if needle in fold(row[0])]


def _collect(wrapper, deadline: float, depth: int = 0) -> list[Control]:
    """Read the controls that can be clicked or typed into.

    Text fields are fetched directly. A sidebar full of links and buttons
    would otherwise fill the walk before the prompt box, which sits deep in
    the page.
    """
    found: list[Control] = []
    seen: set[tuple[str, str, str]] = set()

    def add(child) -> None:
        try:
            info = child.element_info
            kind = info.control_type or ""
            name = (info.name or "").strip()
            auto = (info.automation_id or "").strip()
            klass = info.class_name or ""
        except Exception:
            return
        if kind not in _INTERACTIVE:
            return
        if not (name or auto or kind in {"Edit", "Document"}):
            return
        key = (kind, name, auto)
        if key in seen:
            return
        seen.add(key)
        found.append(Control(name, kind, auto, klass, child))

    for kind, limit in (("Edit", 8), ("Document", 4), ("ComboBox", 4)):
        try:
            nodes = wrapper.descendants(control_type=kind)
        except Exception:
            nodes = []
        for child in list(nodes)[:limit]:
            if time.monotonic() > deadline:
                return found
            add(child)

    counts = {"Button": 0, "Hyperlink": 0, "other": 0}
    caps = {"Button": 10, "Hyperlink": 6, "other": 6}
    visits = 0

    def walk(node, level: int) -> None:
        nonlocal visits
        if level > _WALK_DEPTH or time.monotonic() > deadline or visits > 400:
            return
        try:
            children = node.children()
        except Exception:
            return
        for child in children:
            if time.monotonic() > deadline or visits > 400:
                return
            visits += 1
            try:
                kind = child.element_info.control_type or ""
            except Exception:
                continue
            bucket = kind if kind in caps else "other"
            if kind in _INTERACTIVE and kind not in {"Edit", "Document", "ComboBox"}:
                if counts[bucket] < caps[bucket]:
                    before = len(found)
                    add(child)
                    if len(found) > before:
                        counts[bucket] += 1
            walk(child, level + 1)

    walk(wrapper, depth)
    return found


def _lines(controls: list[Control]) -> str:
    rows = []
    for control in controls:
        extra = f" id={control.automation_id}" if control.automation_id else ""
        rich = " richtext" if _rich(control) else ""
        rows.append(f"{control.control_type} \"{control.name}\"{extra}{rich}")
    return " | ".join(rows)


def _focus(wrapper) -> None:
    try:
        wrapper.set_focus()
    except Exception:
        pass


def _read_back(control: Control) -> str:
    wrapper = control.wrapper
    for reader in (
        lambda: wrapper.get_value(),
        lambda: wrapper.window_text(),
    ):
        try:
            text = reader()
        except Exception:
            continue
        if isinstance(text, str):
            return text
    return ""


def _write_value(control: Control, text: str) -> None:
    control.wrapper.set_edit_text(text)


def _paste(control: Control, text: str) -> None:
    import pyperclip

    previous = None
    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    pyperclip.copy(text)
    _focus(control.wrapper)
    try:
        control.wrapper.click_input()
    except Exception:
        control.wrapper.click()
    time.sleep(0.15)
    from pywinauto.keyboard import send_keys
    send_keys("^v")
    # The target reads the clipboard on the paste. Restore after that lands.
    time.sleep(0.35)
    if previous is not None and previous != text:
        try:
            pyperclip.copy(previous)
        except Exception:
            pass


def _require_windows() -> str | None:
    if sys.platform != "win32":
        return outcome.failed(
            "openclaw",
            "OpenCLAW drives the Windows UI Automation tree, and this is not Windows",
        )
    return None


def _resolve_window(query: str):
    if not (query or "").strip():
        return None, outcome.failed(
            "openclaw", "name the window. Call observe and pass one of those titles",
        )
    matches = _match_windows(query)
    if not matches:
        titles = [title for title, _ in _windows()]
        shown = " | ".join(titles[:8]) or "none"
        return None, outcome.failed(
            "openclaw",
            f"no visible window matches that title. Open windows: {shown}",
            window=query,
        )
    if len(matches) > 1:
        shown = " | ".join(title for title, _ in matches[:6])
        return None, outcome.ask(
            "openclaw",
            f"which window: {shown}",
            window=query,
        )
    return matches[0], None


def _resolve_control(wrapper, target: str):
    controls = _collect(wrapper, time.monotonic() + _WALK_SECONDS)
    if not (target or "").strip():
        edits = [item for item in controls if item.control_type in {"Edit", "Document"}]
        if len(edits) == 1:
            return edits[0], controls, None
        return None, controls, outcome.ask(
            "openclaw",
            "which control. Pass a target from this list: " + (_lines(controls) or "none found"),
        )
    chosen, tied = _pick(controls, target)
    if chosen is not None:
        return chosen, controls, None
    if tied:
        return None, controls, outcome.ask(
            "openclaw",
            "which control: " + _lines(tied),
            target=target,
        )
    return None, controls, None


def execute(task: dict | None) -> str:
    """Run one UI action and return a status line for the orchestrator."""
    task = task or {}
    command = str(task.get("command") or task.get("action") or "").strip().lower()
    if command == "input_text":
        command = "type"
    blocked = _require_windows()
    if blocked:
        return blocked
    try:
        if command == "observe":
            return _observe(str(task.get("window") or task.get("title") or ""))
        if command == "click":
            return _click(
                str(task.get("window") or task.get("title") or ""),
                str(task.get("target") or task.get("description") or ""),
            )
        if command in {"type", "paste"}:
            return _type(
                str(task.get("window") or task.get("title") or ""),
                str(task.get("target") or task.get("description") or ""),
                str(task.get("text") or ""),
                force_clipboard=command == "paste" or bool(task.get("rich_text")),
            )
        return outcome.failed(
            "openclaw",
            "command must be observe, click, type, or paste",
            command=command or "missing",
        )
    except Exception as exc:
        print(f"[OpenCLAW] {command} failed: {exc}")
        return outcome.failed("openclaw", str(exc), command=command)


def click_control(window: str, target: str) -> str | None:
    """Click a named control.

    None means the accessibility tree has no such control, so the caller may
    fall back to a screenshot. Any other string is the final answer — including
    a question when two windows match — and must not be followed by a guess.
    """
    if not (window or "").strip() or not (target or "").strip():
        return None
    try:
        result = execute({"command": "click", "window": window, "target": target})
    except Exception as exc:
        print(f"[OpenCLAW] click unavailable: {exc}")
        return None
    if "reason_code=not_in_tree" in result:
        return None
    return result


def _observe(window: str) -> str:
    if not window.strip():
        try:
            from openclaw.hands import titles
            titled = titles()
        except Exception:
            titled = None
        titles_found = titled if titled else [title for title, _ in _windows()]
        if not titles_found:
            return outcome.failed("openclaw", "no visible windows to read")
        return outcome.done(
            "openclaw",
            command="observe",
            windows=" | ".join(titles_found[:12]),
            verified=True,
        )
    match, error = _resolve_window(window)
    if error:
        return error
    title, wrapper = match
    controls = _collect(wrapper, time.monotonic() + _WALK_SECONDS)
    if not controls:
        return outcome.unverified(
            "openclaw",
            "the window is there but its controls were not in the accessibility tree",
            command="observe",
            window=title,
        )
    return outcome.done(
        "openclaw",
        command="observe",
        window=title,
        controls=_lines(controls),
        verified=True,
    )


def _click(window: str, target: str) -> str:
    if not target.strip():
        return outcome.failed("openclaw", "name the control to click", window=window)
    try:
        from openclaw.hands import try_click
        handled = try_click(window, target)
        if handled:
            return handled
    except Exception as exc:
        print(f"[OpenCLAW] cua click skipped: {exc}")
    match, error = _resolve_window(window)
    if error:
        return error
    title, wrapper = match
    control, controls, error = _resolve_control(wrapper, target)
    if error:
        return error
    if control is None:
        return outcome.failed(
            "openclaw",
            "that control is not in the accessibility tree. Controls seen: "
            + (_lines(controls) or "none"),
            command="click",
            window=title,
            reason_code="not_in_tree",
        )
    _focus(wrapper)
    if control.control_type in {"Edit", "Document"}:
        control.wrapper.click_input()
        how = "click"
    else:
        try:
            control.wrapper.invoke()
            how = "invoke"
        except Exception:
            control.wrapper.click_input()
            how = "click"
    print(f"[OpenCLAW] {how} {control.label()} in {title!r}")
    return outcome.done(
        "openclaw",
        command="click",
        window=title,
        control=control.label(),
        via=how,
        verified=True,
    )


def _type(window: str, target: str, text: str, force_clipboard: bool) -> str:
    if not text:
        return outcome.failed("openclaw", "there is no text to write", window=window)
    try:
        from openclaw.hands import try_type
        handled = try_type(window, target, text, force_clipboard)
        if handled:
            return handled
    except Exception as exc:
        print(f"[OpenCLAW] cua type skipped: {exc}")
    match, error = _resolve_window(window)
    if error:
        return error
    title, wrapper = match
    control, controls, error = _resolve_control(wrapper, target)
    if error:
        return error
    if control is None:
        return outcome.failed(
            "openclaw",
            "that field is not in the accessibility tree. Fields seen: "
            + (_lines(controls) or "none"),
            command="type",
            window=title,
            reason_code="not_in_tree",
        )
    _focus(wrapper)
    rich = force_clipboard or _rich(control)
    if not rich:
        try:
            _write_value(control, text)
            written = _read_back(control)
            if text in written:
                print(f"[OpenCLAW] value set on {control.label()} in {title!r}")
                return outcome.done(
                    "openclaw",
                    command="type",
                    window=title,
                    control=control.label(),
                    via="value",
                    verified=True,
                )
            rich = True
        except Exception as exc:
            print(f"[OpenCLAW] value set refused ({exc}); using clipboard")
            rich = True
    if rich:
        _paste(control, text)
        written = _read_back(control)
        if written and text in written:
            print(f"[OpenCLAW] clipboard paste confirmed in {title!r}")
            return outcome.done(
                "openclaw",
                command="type",
                window=title,
                control=control.label(),
                via="clipboard",
                verified=True,
            )
        print(f"[OpenCLAW] clipboard paste sent to {control.label()} in {title!r}")
        return outcome.unverified(
            "openclaw",
            "the text was pasted from the clipboard, and this control does not "
            "expose its contents to be read back",
            command="type",
            window=title,
            control=control.label(),
            via="clipboard",
        )
    return outcome.failed("openclaw", "the field did not accept the text", window=title)
