"""Protocol-agnostic Gemini Live client, FakeLiveSession, and mid-tool safety guard."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
import inspect
import logging
import os
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Protocol, Sequence, runtime_checkable

logger = logging.getLogger(__name__)

DEFAULT_LIVE_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-preview-12-2025",
)


class LiveDisconnectError(RuntimeError):
    """Raised when the underlying Live session disconnects."""


class ResumptionRejectedError(LiveDisconnectError):
    """Raised when the Live server rejects a session resumption handle."""


@dataclass(frozen=True)
class ToolCallRequest:
    """Normalized tool call emitted by a Gemini Live frame."""

    call_id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class LiveFrame:
    """Protocol-agnostic frame yielded by a LiveSessionProtocol."""

    audio_pcm: bytes = b""
    input_transcript: str = ""
    output_transcript: str = ""
    turn_complete: bool = False
    tool_calls: tuple[ToolCallRequest, ...] = ()
    resumption_handle: str | None = None
    resumable: bool = False


@runtime_checkable
class LiveSessionProtocol(Protocol):
    """Minimal async protocol implemented by both real and fake Live sessions."""

    def receive(self) -> AsyncIterator[LiveFrame]:
        """Yield incoming LiveFrames until closed or disconnected."""
        ...

    async def send_realtime_audio(self, pcm: bytes) -> None:
        """Stream raw 16 kHz PCM16 mono audio bytes to the Live session."""
        ...

    async def send_client_content(self, text: str, *, turn_complete: bool = True) -> None:
        """Send client text content (MUST NOT be called with open tool_calls)."""
        ...

    async def send_tool_response(
        self,
        call_id: str,
        name: str,
        response: dict[str, Any],
    ) -> None:
        """Send a structured tool response for an open tool call."""
        ...

    async def close(self) -> None:
        """Close the session and release resources."""
        ...


_EOF_SENTINEL = object()


class FakeLiveSession:
    """Deterministic in-memory Live session for offline unit and integration tests.

    Enforces the critical Gemini Live invariant: calling ``send_client_content``
    while any ``tool_call`` yielded by ``receive()`` has not yet received its
    ``send_tool_response`` raises ``RuntimeError``.
    """

    def __init__(
        self,
        *,
        resumption_handle: str | None = None,
        reject_resumption: bool = False,
        initial_frames: Iterable[LiveFrame] = (),
    ) -> None:
        self.resumption_handle = resumption_handle
        self.reject_resumption = reject_resumption
        self.closed = False

        self.sent_audio: list[bytes] = []
        self.sent_client_contents: list[dict[str, Any]] = []
        self.sent_tool_responses: list[dict[str, Any]] = []
        self.open_tool_calls: set[str] = set()

        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        for frame in initial_frames:
            self._queue.put_nowait(frame)

    def push_frame(self, frame: LiveFrame) -> None:
        """Enqueue a LiveFrame to be yielded by ``receive()``."""
        self._queue.put_nowait(frame)

    def push_disconnect(self, reason: str = "connection_closed") -> None:
        """Enqueue a disconnect error that terminates ``receive()``."""
        self._queue.put_nowait(LiveDisconnectError(reason))

    def push_eof(self) -> None:
        """Enqueue clean end-of-stream for ``receive()``."""
        self._queue.put_nowait(_EOF_SENTINEL)

    async def receive(self) -> AsyncIterator[LiveFrame]:
        while not self.closed:
            item = await self._queue.get()
            if item is _EOF_SENTINEL:
                return
            if isinstance(item, BaseException):
                raise item
            frame: LiveFrame = item
            for tc in frame.tool_calls:
                self.open_tool_calls.add(tc.call_id)
            yield frame

    async def send_realtime_audio(self, pcm: bytes) -> None:
        if self.closed:
            raise LiveDisconnectError("session_closed")
        self.sent_audio.append(bytes(pcm))

    async def send_client_content(self, text: str, *, turn_complete: bool = True) -> None:
        if self.closed:
            raise LiveDisconnectError("session_closed")
        if self.open_tool_calls:
            raise RuntimeError(
                "Protocol violation: send_client_content called while tool_call(s) "
                f"are still open: {sorted(self.open_tool_calls)}"
            )
        self.sent_client_contents.append(
            {"text": text, "turn_complete": bool(turn_complete)}
        )

    async def send_tool_response(
        self,
        call_id: str,
        name: str,
        response: dict[str, Any],
    ) -> None:
        if self.closed:
            raise LiveDisconnectError("session_closed")
        self.open_tool_calls.discard(call_id)
        self.sent_tool_responses.append(
            {"call_id": call_id, "name": name, "response": dict(response)}
        )

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._queue.put_nowait(_EOF_SENTINEL)


SessionFactory = Callable[
    [str | None],
    Awaitable[LiveSessionProtocol] | LiveSessionProtocol,
]

GenAiClientFactory = Callable[[str], Any]


def _normalize_tool_declarations(
    tool_declarations: Sequence[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Normalize function declarations into google-genai LiveConnectConfig ``tools`` format."""
    if not tool_declarations:
        return None
    items = [dict(item) for item in tool_declarations]
    if all("function_declarations" in item for item in items):
        return items
    return [{"function_declarations": items}]


def _is_resumption_rejection(exc: BaseException) -> bool:
    """Return True when a Live connect error indicates a rejected resumption handle."""
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(token in text for token in ("resum", "handle", "invalid_argument"))


def _is_model_fallback_error(exc: BaseException) -> bool:
    """Return True when a Live connect error should advance to the next ladder model."""
    text = f"{type(exc).__name__}: {exc}".upper()
    return any(
        token in text
        for token in ("429", "RESOURCE_EXHAUSTED", "NOT_FOUND", "404")
    )


class GoogleGenAiLiveSession:
    """Real Gemini Live session backed by lazy-imported ``google-genai``."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        system_instruction: str = "",
        tool_declarations: list[dict[str, Any]] | None = None,
        voice_name: str = "Charon",
        language_code: str = "pt-BR",
        resumption_handle: str | None = None,
        genai_client_factory: GenAiClientFactory | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._system_instruction = system_instruction
        self._tool_declarations = list(tool_declarations) if tool_declarations else None
        self._voice_name = voice_name
        self._language_code = language_code or "pt-BR"
        self._resumption_handle = resumption_handle
        self._genai_client_factory = genai_client_factory

        self._client: Any = None
        self._cm: Any = None
        self._raw_session: Any = None
        self._closed = False
        self._types: Any = None

    @property
    def model(self) -> str:
        return self._model

    @property
    def closed(self) -> bool:
        return self._closed

    def _import_genai(self) -> tuple[Any, Any]:
        try:
            from google import genai  # type: ignore[import-not-found]
            from google.genai import types  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "google-genai is required for real Gemini Live sessions; "
                "install google-genai or pass a custom session_factory."
            ) from exc
        return genai, types

    def _build_live_config(self, types: Any) -> Any:
        config_kwargs: dict[str, Any] = {
            "response_modalities": ["AUDIO"],
            "input_audio_transcription": types.AudioTranscriptionConfig(),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
        }
        if self._voice_name:
            config_kwargs["speech_config"] = types.SpeechConfig(
                language_code=self._language_code,
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=self._voice_name
                    )
                )
            )
        if self._system_instruction:
            config_kwargs["system_instruction"] = self._system_instruction
        normalized_tools = _normalize_tool_declarations(self._tool_declarations)
        if normalized_tools:
            config_kwargs["tools"] = normalized_tools
        if self._resumption_handle:
            config_kwargs["session_resumption"] = types.SessionResumptionConfig(
                handle=self._resumption_handle
            )
        return types.LiveConnectConfig(**config_kwargs)

    async def connect(self) -> None:
        """Open the underlying ``client.aio.live.connect`` context manager."""
        genai, types = self._import_genai()
        self._types = types
        if self._genai_client_factory is not None:
            self._client = self._genai_client_factory(self._api_key)
        else:
            self._client = genai.Client(api_key=self._api_key)

        live_config = self._build_live_config(types)
        self._cm = self._client.aio.live.connect(model=self._model, config=live_config)
        self._raw_session = await self._cm.__aenter__()
        self._closed = False

    @staticmethod
    def _convert_message(msg: Any) -> LiveFrame | None:
        audio_chunks: list[bytes] = []
        input_transcript = ""
        output_transcript = ""
        turn_complete = False
        tool_calls_list: list[ToolCallRequest] = []
        resumption_handle: str | None = None
        resumable = False

        server_content = getattr(msg, "server_content", None)
        if server_content is not None:
            model_turn = getattr(server_content, "model_turn", None)
            parts = getattr(model_turn, "parts", None) or ()
            for part in parts:
                inline_data = getattr(part, "inline_data", None)
                if inline_data is None:
                    continue
                data = getattr(inline_data, "data", None)
                mime = (getattr(inline_data, "mime_type", None) or "").lower()
                if data and (not mime or "audio" in mime or "pcm" in mime):
                    audio_chunks.append(bytes(data))

            in_tx = getattr(server_content, "input_transcription", None)
            if in_tx is not None:
                input_transcript = str(getattr(in_tx, "text", None) or "")

            out_tx = getattr(server_content, "output_transcription", None)
            if out_tx is not None:
                output_transcript = str(getattr(out_tx, "text", None) or "")

            turn_complete = bool(getattr(server_content, "turn_complete", False))

        tool_call = getattr(msg, "tool_call", None)
        if tool_call is not None:
            function_calls = getattr(tool_call, "function_calls", None) or ()
            for fc in function_calls:
                call_id = str(getattr(fc, "id", None) or "")
                name = str(getattr(fc, "name", None) or "")
                raw_args = getattr(fc, "args", None)
                args = dict(raw_args) if isinstance(raw_args, dict) else {}
                if name:
                    tool_calls_list.append(
                        ToolCallRequest(call_id=call_id, name=name, args=args)
                    )

        resumption = getattr(msg, "session_resumption_update", None)
        if resumption is not None:
            handle = getattr(resumption, "new_handle", None) or getattr(
                resumption, "handle", None
            )
            if handle:
                resumption_handle = str(handle)
            resumable = bool(getattr(resumption, "resumable", False))

        audio_pcm = b"".join(audio_chunks)
        if not (
            audio_pcm
            or input_transcript
            or output_transcript
            or turn_complete
            or tool_calls_list
            or resumption_handle
            or resumable
        ):
            return None

        return LiveFrame(
            audio_pcm=audio_pcm,
            input_transcript=input_transcript,
            output_transcript=output_transcript,
            turn_complete=turn_complete,
            tool_calls=tuple(tool_calls_list),
            resumption_handle=resumption_handle,
            resumable=resumable,
        )

    async def receive(self) -> AsyncIterator[LiveFrame]:
        if self._closed or self._raw_session is None:
            raise LiveDisconnectError("session_closed")
        try:
            while not self._closed:
                yielded_any = False
                async for msg in self._raw_session.receive():
                    if self._closed:
                        return
                    yielded_any = True
                    frame = self._convert_message(msg)
                    if frame is not None:
                        yield frame
                if not yielded_any:
                    return
        except asyncio.CancelledError:
            raise
        except LiveDisconnectError:
            raise
        except Exception as exc:
            if self._closed:
                return
            raise LiveDisconnectError(str(exc) or type(exc).__name__) from exc

    async def send_realtime_audio(self, pcm: bytes) -> None:
        if self._closed or self._raw_session is None:
            raise LiveDisconnectError("session_closed")
        types = self._types
        if types is None:
            _, types = self._import_genai()
            self._types = types
        await self._raw_session.send_realtime_input(
            audio=types.Blob(data=bytes(pcm), mime_type="audio/pcm;rate=16000")
        )

    async def send_client_content(self, text: str, *, turn_complete: bool = True) -> None:
        if self._closed or self._raw_session is None:
            raise LiveDisconnectError("session_closed")
        await self._raw_session.send_client_content(
            turns={"role": "user", "parts": [{"text": text}]},
            turn_complete=turn_complete,
        )

    async def send_tool_response(
        self,
        call_id: str,
        name: str,
        response: dict[str, Any],
    ) -> None:
        if self._closed or self._raw_session is None:
            raise LiveDisconnectError("session_closed")
        types = self._types
        if types is None:
            _, types = self._import_genai()
            self._types = types
        await self._raw_session.send_tool_response(
            function_responses=[
                types.FunctionResponse(id=call_id, name=name, response=response)
            ]
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        cm = self._cm
        self._cm = None
        self._raw_session = None
        if cm is not None:
            with contextlib.suppress(Exception):
                await cm.__aexit__(None, None, None)


class LiveClient:
    """Manages Live session lifecycle, resumption handles, and mid-tool safety."""

    def __init__(
        self,
        session_factory: SessionFactory | None = None,
        *,
        api_key: str | None = None,
        model: str | None = None,
        models: Sequence[str] | None = None,
        system_instruction: str = "",
        tool_declarations: list[dict[str, Any]] | None = None,
        voice_name: str = "Charon",
        language_code: str = "pt-BR",
        genai_client_factory: GenAiClientFactory | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._api_key = api_key
        if models:
            cleaned = tuple(str(m).strip() for m in models if str(m).strip())
            self._models: tuple[str, ...] = cleaned or DEFAULT_LIVE_MODELS
        elif model:
            self._models = (model,)
        else:
            self._models = DEFAULT_LIVE_MODELS
        self._model = self._models[0]
        self._active_model: str | None = None
        self._system_instruction = system_instruction
        self._tool_declarations = list(tool_declarations) if tool_declarations else None
        self._voice_name = voice_name
        self._language_code = language_code or "pt-BR"
        self._genai_client_factory = genai_client_factory

        self._session: LiveSessionProtocol | None = None
        self._connected = False
        self._inflight_tool_calls = 0
        self._resumption_handle: str | None = None
        self._connect_count = 0

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    @property
    def active_model(self) -> str | None:
        return self._active_model

    @property
    def inflight_tool_calls(self) -> int:
        return self._inflight_tool_calls

    @property
    def resumption_handle(self) -> str | None:
        return self._resumption_handle

    @resumption_handle.setter
    def resumption_handle(self, value: str | None) -> None:
        self._resumption_handle = value

    @property
    def connected(self) -> bool:
        return self._connected and self._session is not None

    @property
    def session(self) -> LiveSessionProtocol | None:
        return self._session

    @property
    def connect_count(self) -> int:
        return self._connect_count

    def begin_tool_call(self, count: int = 1) -> int:
        """Atomically increment inflight_tool_calls."""
        self._inflight_tool_calls += max(1, count)
        return self._inflight_tool_calls

    def end_tool_call(self, count: int = 1) -> int:
        """Atomically decrement inflight_tool_calls (clamped at 0)."""
        self._inflight_tool_calls = max(0, self._inflight_tool_calls - max(1, count))
        return self._inflight_tool_calls

    @contextlib.contextmanager
    def tool_call_scope(self, count: int = 1):
        """Context manager guaranteeing inflight_tool_calls is balanced."""
        self.begin_tool_call(count)
        try:
            yield
        finally:
            self.end_tool_call(count)

    def update_from_frame(self, frame: LiveFrame) -> None:
        """Track the latest resumable session handle advertised by the server."""
        if frame.resumable and frame.resumption_handle:
            self._resumption_handle = frame.resumption_handle

    async def connect(self, *, use_resumption: bool = True) -> LiveSessionProtocol:
        """Open a Live session via the injected factory or lazy google-genai."""
        handle = self._resumption_handle if use_resumption else None
        session = await self._open_session(handle)
        self._session = session
        self._connected = True
        self._connect_count += 1
        return session

    async def reconnect(self) -> tuple[bool, LiveSessionProtocol]:
        """Close current session and reconnect, trying resumption handle first.

        Returns ``(resumed_handle, session)``. If the server rejects the
        resumption handle, clears it and opens a fresh session.
        """
        await self.close()

        if self._resumption_handle:
            try:
                session = await self.connect(use_resumption=True)
                return True, session
            except ResumptionRejectedError:
                logger.info("Resumption handle rejected; opening fresh Live session")
                self._resumption_handle = None

        session = await self.connect(use_resumption=False)
        return False, session

    async def close(self) -> None:
        """Close the active session if any."""
        session = self._session
        self._session = None
        self._connected = False
        if session is not None:
            with contextlib.suppress(Exception):
                await session.close()

    async def receive(self) -> AsyncIterator[LiveFrame]:
        """Yield LiveFrames from the active session while updating resumption state."""
        session = self._session
        if not self._connected or session is None:
            raise LiveDisconnectError("not_connected")
        async for frame in session.receive():
            self.update_from_frame(frame)
            yield frame

    async def send_realtime_audio(self, pcm: bytes) -> bool:
        """Send realtime PCM audio if connected."""
        if not self.connected or self._session is None:
            return False
        await self._session.send_realtime_audio(pcm)
        return True

    async def safe_send_client_content(
        self,
        text: str,
        *,
        turn_complete: bool = True,
    ) -> bool:
        """Send client content ONLY when connected and no tool calls are inflight.

        Returns ``False`` without touching the session if ``inflight_tool_calls > 0``
        or the session is disconnected.
        """
        if self._inflight_tool_calls > 0:
            logger.debug(
                "Refusing safe_send_client_content while %d tool call(s) are inflight",
                self._inflight_tool_calls,
            )
            return False
        if not self.connected or self._session is None:
            return False
        await self._session.send_client_content(text, turn_complete=turn_complete)
        return True

    async def send_tool_response(
        self,
        call_id: str,
        name: str,
        response: dict[str, Any],
    ) -> bool:
        """Send a tool response on the active session."""
        if not self.connected or self._session is None:
            return False
        await self._session.send_tool_response(call_id, name, response)
        return True

    async def _open_session(self, resumption_handle: str | None) -> LiveSessionProtocol:
        if self._session_factory is not None:
            result = self._session_factory(resumption_handle)
            session = await result if inspect.isawaitable(result) else result
            if isinstance(session, FakeLiveSession) and resumption_handle and session.reject_resumption:
                raise ResumptionRejectedError("resumption_handle_rejected")
            return session
        return await self._open_google_genai_session(resumption_handle)

    async def _open_google_genai_session(
        self,
        resumption_handle: str | None,
    ) -> LiveSessionProtocol:
        """Open a real google-genai Live session, walking the configured model ladder."""
        api_key = (self._api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not configured")

        last_exc: Exception | None = None
        for idx, model_name in enumerate(self._models):
            session = GoogleGenAiLiveSession(
                api_key=api_key,
                model=model_name,
                system_instruction=self._system_instruction,
                tool_declarations=self._tool_declarations,
                voice_name=self._voice_name,
                language_code=self._language_code,
                resumption_handle=resumption_handle,
                genai_client_factory=self._genai_client_factory,
            )
            try:
                await session.connect()
                self._active_model = model_name
                self._model = model_name
                return session
            except Exception as exc:
                await session.close()
                if resumption_handle and _is_resumption_rejection(exc):
                    raise ResumptionRejectedError(str(exc)) from exc
                if _is_model_fallback_error(exc) and idx + 1 < len(self._models):
                    logger.warning(
                        "Live model %s failed (%s); falling back to next model in ladder",
                        model_name,
                        exc,
                    )
                    last_exc = exc
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No Live models configured")
