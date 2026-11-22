"""cua-driver backend for OpenCLAW.

The driver names a control and clicks that control. A RichText or web field
is then filled from the clipboard, not by typed keystrokes.
"""
from __future__ import annotations

import asyncio
import re

from core.appidentity import fold
from core import outcome

_driver = None
_CHROME_BUTTONS = {
    "close", "minimize", "maximize", "restore",
    "fechar", "minimizar", "maximizar", "restaurar",
}


def _runtime():
    global _driver
    if _driver is None:
        from cua_driver import CuaDriver
        _driver = CuaDriver.create()
    return _driver


def _run(coro):
    return asyncio.run(coro)


def _help_map(markdown: str) -> dict[int, str]:
    found: dict[int, str] = {}
    for line in (markdown or "").splitlines():
        match = re.search(r"\[(\d+)\].*?help=\"([^\"]*)\"", line)
        if match:
            found[int(match.group(1))] = match.group(2)
    return found


def _windows(listed) -> list:
    rows = []
    for window in listed.windows or []:
        title = (window.title or "").strip()
        if not title or title.upper().startswith("JARVIS"):
            continue
        if title.casefold() in {"program manager"} or fold(title) in {"barradetarefas", "taskbar"}:
            continue
        rows.append(window)
    return rows


def _match(rows, query: str) -> list:
    needle = fold(query)
    if not needle:
        return rows
    exact = [row for row in rows if fold(row.title) == needle]
    if exact:
        return exact
    return [row for row in rows if needle in fold(row.title or "")]


def _score(element, hint: str, query: str) -> int:
    needle = fold(query)
    if len(needle) < 2 or not element.element_token:
        return -1
    label = fold(element.label or "")
    extra = fold(f"{element.value or ''} {element.value_description or ''} {hint}")
    if label in _CHROME_BUTTONS and label not in needle:
        return -1
    if label == needle or fold(hint) == needle:
        return 100
    points = 0
    if label and len(label) >= 3 and (needle in label or label in needle):
        points = 70
    if extra and len(fold(hint) or extra) >= 3 and (needle in extra or extra in needle):
        points = max(points, 80)
    role = fold(element.role or "")
    if role and role == needle:
        points = max(points, 40)
    if (element.role or "").casefold() in {"edit", "document"} and points:
        points += 10
    return points


def _best(elements, hints, query: str):
    ranked = []
    for element in elements or []:
        score = _score(element, hints.get(element.element_index, ""), query)
        if score >= 40:
            ranked.append((score, element))
    if not ranked:
        return None, []
    ranked.sort(key=lambda item: item[0], reverse=True)
    best = ranked[0][0]
    tied = [element for score, element in ranked if score == best]
    if len(tied) == 1:
        return tied[0], tied
    return None, tied


def _label(element, hint: str) -> str:
    name = element.label or hint or element.value_description or "(unnamed)"
    web = " richtext" if element.in_web_content or (element.role or "").casefold() == "document" else ""
    return f"{element.role} \"{name}\"{web}"


async def _listed():
    from cua_driver import ListWindowsInput
    return await _runtime().list_windows(ListWindowsInput(pid=None, on_screen_only=False))


async def _state(window):
    from cua_driver import GetWindowStateInput
    return await _runtime().get_window_state(GetWindowStateInput(
        pid=int(window.pid),
        window_id=int(window.window_id),
        session=None,
        query=None,
        include_accessibility_tree=True,
        include_screenshot=False,
        screenshot_out_file=None,
        max_elements=800,
        max_depth=40,
        max_dimension=None,
        max_image_dimension=None,
        timeout_ms=20000,
        full_output=True,
    ))


async def _click_element(window, element) -> None:
    from cua_driver import (
        ActionTarget, ClickButton, ClickInput, ClickPosition, InputDeliveryMode,
    )
    target = ActionTarget.WINDOW(pid=int(window.pid), window_id=int(window.window_id))
    position = ClickPosition.ELEMENT(element_token=element.element_token)
    last = None
    for mode in (InputDeliveryMode.BACKGROUND, InputDeliveryMode.FOREGROUND):
        try:
            await _runtime().click(ClickInput(
                target=target,
                position=position,
                delivery_mode=mode,
                session=None,
                button=ClickButton.LEFT,
                count=1,
            ))
            return
        except Exception as exc:
            last = exc
    raise RuntimeError(str(last) if last else "click refused")


async def _paste(window, element, text: str) -> None:
    from cua_driver import (
        ActionTarget, ClipboardWriteInput, HotkeyInput,
    )
    await _click_element(window, element)
    await _runtime().clipboard_write(ClipboardWriteInput(
        text=text, image_path=None, file_path=None, session=None,
    ))
    target = ActionTarget.WINDOW(pid=int(window.pid), window_id=int(window.window_id))
    await _runtime().hotkey(HotkeyInput(
        keys=["ctrl", "v"], target=target, scope=None, session=None,
    ))


async def _type_plain(window, text: str) -> None:
    from cua_driver import ActionTarget, TypeTextInput
    target = ActionTarget.WINDOW(pid=int(window.pid), window_id=int(window.window_id))
    await _runtime().type_text(TypeTextInput(
        text=text, target=target, scope=None, session=None,
    ))


def titles() -> list[str] | None:
    try:
        listed = _run(_listed())
    except Exception as exc:
        print(f"[OpenCLAW] cua window list unavailable: {exc}")
        return None
    return [window.title for window in _windows(listed)]


def _resolve(query: str):
    listed = _run(_listed())
    rows = _windows(listed)
    matches = _match(rows, query)
    if not matches:
        return None, None
    if len(matches) > 1:
        shown = " | ".join(window.title for window in matches[:6])
        return None, outcome.ask("openclaw", f"which window: {shown}", window=query)
    if not matches[0].pid:
        return None, None
    return matches[0], None


def try_click(window: str, target: str) -> str | None:
    if not window.strip() or not target.strip():
        return None
    try:
        found, error = _resolve(window)
        if error:
            return error
        if found is None:
            return None
        state = _run(_state(found))
        hints = _help_map(state.tree_markdown or "")
        element, tied = _best(state.elements, hints, target)
        if element is None and tied:
            names = " | ".join(_label(item, hints.get(item.element_index, "")) for item in tied[:6])
            return outcome.ask("openclaw", f"which control: {names}", target=target)
        if element is None:
            return None
        _run(_click_element(found, element))
        name = _label(element, hints.get(element.element_index, ""))
        print(f"[OpenCLAW] cua click {name} in {found.title!r}")
        return outcome.done(
            "openclaw", command="click", window=found.title,
            control=name, via="cua", verified=True,
        )
    except Exception as exc:
        print(f"[OpenCLAW] cua click failed: {exc}")
        return None


def try_type(window: str, target: str, text: str, force_clipboard: bool) -> str | None:
    if not window.strip() or not text:
        return None
    try:
        found, error = _resolve(window)
        if error:
            return error
        if found is None:
            return None
        state = _run(_state(found))
        hints = _help_map(state.tree_markdown or "")
        element, tied = _best(state.elements, hints, target)
        if element is None and tied:
            names = " | ".join(_label(item, hints.get(item.element_index, "")) for item in tied[:6])
            return outcome.ask("openclaw", f"which control: {names}", target=target)
        if element is None:
            return None
        rich = force_clipboard or bool(element.in_web_content) or (element.role or "").casefold() == "document"
        hint = hints.get(element.element_index, "")
        if rich:
            _run(_paste(found, element, text))
            via = "clipboard"
        else:
            _run(_click_element(found, element))
            _run(_type_plain(found, text))
            via = "value"
        name = _label(element, hint)
        print(f"[OpenCLAW] cua {via} {name} in {found.title!r}")
        if rich:
            return outcome.unverified(
                "openclaw",
                "the text was pasted from the clipboard into the named control",
                command="type", window=found.title, control=name, via="clipboard",
            )
        return outcome.done(
            "openclaw", command="type", window=found.title,
            control=name, via=via, verified=True,
        )
    except Exception as exc:
        print(f"[OpenCLAW] cua type failed: {exc}")
        return None
