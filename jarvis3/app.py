"""Unified bootstrap entrypoint and graceful shutdown for Jarvis 3.0 (P0.6)."""
# comentário aceito

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
from datetime import datetime
import importlib
import logging
import os
from pathlib import Path
from typing import Any
import uuid

from jarvis3.adapters.agent_desktop import AgentDesktopAdapter, ensure_agent_desktop_home
from jarvis3.adapters.browser_control import BrowserControlAdapter
from jarvis3.adapters.calendar_sync import CalendarSyncAdapter
from jarvis3.adapters.code_agent import CodeAgentAdapter
from jarvis3.adapters.drive_sync import DriveSyncAdapter
from jarvis3.adapters.http_team import DocsBotAdapter, HttpTeamAdapter
from jarvis3.adapters.teams.colab_slot import ColabSlotAdapter
from jarvis3.adapters.web_research import WebResearchAdapter, WebResearchCache
from jarvis3.google.config import load_google_config
from jarvis3.google.oauth import GoogleOAuthStore
from jarvis3.config.loader import AppConfig, DEFAULT_CONFIG_DIR, load_all_configs
from jarvis3.config.prompts import build_tool_declarations, load_system_prompt
from jarvis3.events import EventBus
from jarvis3.hud.bridge import HudRuntimeWiring, NullUiBridge, UiBridgeProtocol
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.memory.projects import ProjectContextManager
from jarvis3.orchestrator.confirm_policy import ConfirmPolicy
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter
from jarvis3.ptbr import PtBrTextInjector, WindowsClipboard, WindowsPasteDriver
from jarvis3.telemetry import LocalMetricsCollector
from jarvis3.voice.audio_io import AudioIO, SoundDeviceAudioIO
from jarvis3.voice.barge_in import BargeInEngine
from jarvis3.voice.host import VoiceHost
from jarvis3.voice.hotkeys import HotkeyManager
from jarvis3.voice.live_client import LiveClient, SessionFactory
from jarvis3.voice.watchdog import StallWatchdog

logger = logging.getLogger(__name__)

DEFAULT_ROOT_DIR = Path(__file__).resolve().parent.parent


def _strip_inline_comment(value: str) -> str:
    """Strip an unquoted inline `# ...` comment when preceded by whitespace."""
    for idx, ch in enumerate(value):
        if ch == "#" and (idx == 0 or value[idx - 1].isspace()):
            return value[:idx].rstrip()
    return value


def _parse_dotenv_value(raw: str) -> str:
    """Parse a dotenv value, removing matching surrounding single or double quotes."""
    val = raw.strip()
    if not val:
        return ""
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return _strip_inline_comment(val).strip()


def load_dotenv_file(
    env_path: Path | str | None = None,
    *,
    override: bool = False,
) -> dict[str, str]:
    """Load key=value pairs from a `.env` file into `os.environ` using stdlib only.

    - Ignores blank lines and `#` comment lines.
    - Strips surrounding single/double quotes from values.
    - Respects `override=False` (never overwrites existing environment variables).
    - Explicitly refuses to read `.env.example` files.
    """
    target = (DEFAULT_ROOT_DIR / ".env") if env_path is None else Path(env_path)
    if target.name.lower().startswith(".env.example"):
        raise ValueError("Refusing to load .env.example; place secrets in .env instead.")
    if not target.is_file():
        return {}

    loaded: dict[str, str] = {}
    text = target.read_text(encoding="utf-8")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key_raw, val_raw = line.split("=", 1)
        key = key_raw.strip()
        if not key or key.startswith("#"):
            continue
        value = _parse_dotenv_value(val_raw)
        if override or key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


class JarvisApp:
    """Ordered bootstrap container and lifecycle manager for Jarvis 3.0."""

    def __init__(
        self,
        *,
        root_dir: Path | str | None = None,
        data_dir: Path | str | None = None,
        bridge: UiBridgeProtocol | None = None,
        audio_io: AudioIO | None = None,
        session_factory: SessionFactory | None = None,
        enable_hotkeys: bool = False,
        enable_mic_loop: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.root_dir: Path = (
            DEFAULT_ROOT_DIR if root_dir is None else Path(root_dir).resolve()
        )
        candidate_cfg = self.root_dir / "jarvis3" / "config"
        self.config_dir: Path = (
            candidate_cfg if (candidate_cfg / "settings.yaml").is_file() else DEFAULT_CONFIG_DIR
        )
        self.data_dir: Path = (
            (self.root_dir / "data") if data_dir is None else Path(data_dir).resolve()
        )
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # 1. Environment, YAML configs, system prompts, and tool declarations
        if env is None:
            load_dotenv_file(self.root_dir / ".env", override=False)
            env_lookup: Mapping[str, str] = os.environ
        else:
            env_lookup = env

        self.config: AppConfig = load_all_configs(self.config_dir, env=env_lookup)
        self.settings: dict[str, Any] = self.config.settings
        self.endpoints: dict[str, Any] = self.config.endpoints

        prompts_dir = self.config_dir / "prompts"
        self.system_prompt: str = (
            load_system_prompt(prompts_dir)
            if (prompts_dir / "system_core.md").is_file()
            else load_system_prompt()
        )
        self.tool_declarations: list[dict[str, Any]] = build_tool_declarations()

        # 2. EventBus, SessionLedger, and LocalMetricsCollector
        self.event_bus = EventBus()
        today = datetime.now().strftime("%Y-%m-%d")
        self.session_id: str = uuid.uuid4().hex[:8]
        ledger_path = self.data_dir / "ledger" / f"{today}_{self.session_id}.jsonl"
        self.ledger = SessionLedger(ledger_path)
        self.metrics = LocalMetricsCollector(
            self.data_dir / "telemetry",
            event_bus=self.event_bus,
        )

        # 3. ProjectContextManager & ConfirmPolicy
        # Include Desktop so spoken names like "Jarvis 3.0" resolve by folder name.
        desktop = Path.home() / "Desktop"
        search_roots = (self.root_dir,)
        if desktop.is_dir() and desktop.resolve() != self.root_dir:
            search_roots = (self.root_dir, desktop)
        self.project_manager = ProjectContextManager(
            self.data_dir / "projects.json",
            search_roots=search_roots,
            event_bus=self.event_bus,
            ledger=self.ledger,
        )
        # Seed / normalize active project to the workspace root so code_agent
        # and the HUD badge never start on "sem projeto" or a nested package dir.
        self._seed_active_project()
        confirm_cfg = self.settings.get("confirm") or {}
        voice_ttl_s = float(confirm_cfg.get("voice_ttl_s", 45.0))
        self.confirm_policy = ConfirmPolicy(
            event_bus=self.event_bus,
            ledger=self.ledger,
            voice_ttl_s=voice_ttl_s,
        )

        # Process-owned agent-desktop state root (avoids foreign ~/.agent-desktop).
        self.agent_desktop_home = ensure_agent_desktop_home(
            self.data_dir / "agent_desktop_home"
        )

        # 4. AdapterRegistry & real lazy adapter factories
        self.registry = AdapterRegistry(self.config.teams)
        self.registry.register_factory(
            "code_agent",
            lambda team_cfg: CodeAgentAdapter.from_config(
                team_cfg,
                project_manager=self.project_manager,
                confirm_policy=self.confirm_policy,
            ),
        )
        self.registry.register_factory(
            "web_research",
            lambda team_cfg: WebResearchAdapter(
                cache=WebResearchCache(self.data_dir / "web_cache"),
                use_google_grounding=bool(team_cfg.get("use_google_grounding", True)),
            ),
        )
        desktop_home = self.agent_desktop_home
        self.registry.register_factory(
            "agent_desktop",
            lambda _team_cfg, _home=desktop_home: AgentDesktopAdapter(
                text_injector=PtBrTextInjector(
                    WindowsClipboard(),
                    WindowsPasteDriver(),
                ),
                confirm_policy=self.confirm_policy,
                state_home=_home,
            ),
        )
        self.registry.register_factory(
            "colab",
            lambda _team_cfg: ColabSlotAdapter(),
        )
        google_cfg = load_google_config()
        self.google_oauth = GoogleOAuthStore(cfg=google_cfg)
        self.registry.register_factory(
            "drive_sync",
            lambda _team_cfg, _oauth=self.google_oauth, _gcfg=google_cfg: DriveSyncAdapter(
                oauth_store=_oauth,
                cfg=_gcfg,
            ),
        )
        self.registry.register_factory(
            "calendar_sync",
            lambda _team_cfg, _oauth=self.google_oauth, _gcfg=google_cfg: CalendarSyncAdapter(
                oauth_store=_oauth,
                confirm_policy=self.confirm_policy,
                cfg=_gcfg,
            ),
        )
        self.registry.register_factory(
            "browser_control",
            lambda team_cfg: BrowserControlAdapter.from_config(team_cfg),
        )
        endpoints_map = self.endpoints.get("endpoints") or {}
        self.registry.register_factory(
            "hermes_squad",
            lambda team_cfg, _ep=dict(endpoints_map.get("hermes_squad") or {}): (
                HttpTeamAdapter.from_config("hermes_squad", _ep, team_cfg)
            ),
        )
        self.registry.register_factory(
            "openbot_builder",
            lambda team_cfg, _ep=dict(endpoints_map.get("openbot_builder") or {}): (
                HttpTeamAdapter.from_config("openbot_builder", _ep, team_cfg)
            ),
        )
        self.registry.register_factory(
            "docs_bot",
            lambda team_cfg, _ep=dict(endpoints_map.get("docs_bot") or {}): (
                DocsBotAdapter.from_config(_ep, team_cfg)
            ),
        )

        # 5. JobRuntime
        jobs_cfg = self.settings.get("jobs") or {}
        cancel_grace_s = float(jobs_cfg.get("cancel_grace_s", 5.0))
        self.job_runtime = JobRuntime(
            self.registry,
            event_bus=self.event_bus,
            ledger=self.ledger,
            default_cancel_grace_s=cancel_grace_s,
        )

        # 6. Narrator & OrchestratorRouter
        self.narrator = Narrator(
            event_bus=self.event_bus,
            job_runtime=self.job_runtime,
            ledger=self.ledger,
        )
        self.router = OrchestratorRouter(
            job_runtime=self.job_runtime,
            narrator=self.narrator,
            ledger=self.ledger,
            project_manager=self.project_manager,
            confirm_policy=self.confirm_policy,
        )

        # 7. Voice stack (BargeIn, Hotkeys, AudioIO, LiveClient, Watchdog, VoiceHost)
        audio_cfg = self.settings.get("audio") or {}
        voice_cfg = self.settings.get("voice") or {}
        barge_in_cfg = voice_cfg.get("barge_in") or {}
        live_cfg = self.settings.get("live") or {}

        profile = str(audio_cfg.get("profile", "notebook_headset"))
        voice_barge_enabled = bool(barge_in_cfg.get("voice_enabled", False))
        required_blocks = int(barge_in_cfg.get("required_speech_blocks", 6))
        local_stop_enabled = bool(barge_in_cfg.get("local_stop_enabled", True))
        local_stop_blocks_raw = barge_in_cfg.get("local_stop_blocks")
        local_stop_blocks = (
            int(local_stop_blocks_raw) if local_stop_blocks_raw is not None else None
        )
        self.barge_in = BargeInEngine(
            profile=profile,  # type: ignore[arg-type]
            auto_switch=False,
            voice_enabled=voice_barge_enabled,
            required_speech_blocks=required_blocks,
            local_stop_enabled=local_stop_enabled,
            local_stop_blocks=local_stop_blocks,
        )

        hotkey_bindings = {
            "interrupt": str(barge_in_cfg.get("hotkey_interrupt", "ESC")),
            "mute": str(barge_in_cfg.get("hotkey_mute", "F4")),
        }
        self.hotkey_manager = HotkeyManager(bindings=hotkey_bindings)
        self.audio_io: AudioIO = (
            audio_io if audio_io is not None else SoundDeviceAudioIO()
        )

        api_key = str(env_lookup.get("GEMINI_API_KEY", "")).strip()
        models = live_cfg.get("models")
        voice_name = str(live_cfg.get("voice_name", "Puck"))
        self.live_client = LiveClient(
            session_factory=session_factory,
            models=models,
            api_key=api_key,
            system_instruction=self.system_prompt,
            tool_declarations=self.tool_declarations,
            voice_name=voice_name,
        )

        stall_timeout_s = float(voice_cfg.get("stall_timeout_s", 35.0))
        self.watchdog = StallWatchdog(timeout_s=stall_timeout_s)
        tail_ms = float(barge_in_cfg.get("tail_ms", 250.0))
        stream_mic_while_speaking = bool(
            barge_in_cfg.get("stream_mic_while_speaking", False)
        )

        self.voice_host = VoiceHost(
            live_client=self.live_client,
            audio_io=self.audio_io,
            barge_in=self.barge_in,
            router=self.router,
            narrator=self.narrator,
            job_runtime=self.job_runtime,
            ledger=self.ledger,
            event_bus=self.event_bus,
            watchdog=self.watchdog,
            tail_ms=tail_ms,
            enable_mic_loop=enable_mic_loop,
            stream_mic_while_speaking=stream_mic_while_speaking,
        )

        self.hotkey_manager.register(
            "interrupt", lambda: self.voice_host.handle_hotkey("interrupt")
        )
        self.hotkey_manager.register(
            "mute", lambda: self.voice_host.handle_hotkey("mute")
        )
        self.hotkey_manager.register(
            "ptt", lambda: self.voice_host.handle_hotkey("ptt")
        )

        # 8. HUD Runtime Wiring
        self.bridge: UiBridgeProtocol = (
            bridge if bridge is not None else NullUiBridge()
        )
        self.wiring = HudRuntimeWiring(
            bridge=self.bridge,
            event_bus=self.event_bus,
            job_runtime=self.job_runtime,
            ledger=self.ledger,
            voice_host=self.voice_host,
            project_manager=self.project_manager,
            router=self.router,
            confirm_policy=self.confirm_policy,
            on_shutdown=self.request_shutdown,
        )
        # Seed may have published project_changed before the wiring subscribed;
        # push the current active project so the HUD badge is never stuck empty.
        self.wiring.publish_active_project()

        # Lifecycle state
        self._enable_hotkeys = bool(enable_hotkeys)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._shutdown_requested = False
        self._started = False
        self._shut_down = False

    def _seed_active_project(self) -> None:
        """Ensure the workspace root is the active project with a stable alias."""
        root = self.root_dir.resolve()
        active = self.project_manager.get_active()
        # Re-seed when empty OR when a prior boot pointed at the nested jarvis3/
        # package directory instead of the workspace root.
        nested_pkg = (root / "jarvis3").resolve()
        if active is None or active.resolve() == nested_pkg:
            self.project_manager.set_project(str(root), alias="Jarvis 3.0")

    @property
    def shutdown_requested(self) -> bool:
        """Return True if shutdown has been requested."""
        return self._shutdown_requested

    async def start(self) -> None:
        """Attach active event loop and start voice host (and hotkeys if enabled)."""
        if self._started:
            return

        loop = asyncio.get_running_loop()
        self._loop = loop
        if self._shutdown_event is None:
            self._shutdown_event = asyncio.Event()
        if self._shutdown_requested:
            self._shutdown_event.set()

        self.event_bus.attach_loop(loop)
        self.hotkey_manager.attach_loop(loop)
        self.wiring._loop = loop

        await self.voice_host.start()
        if self._enable_hotkeys:
            self.hotkey_manager.start_windows_hook()

        self._started = True
        self._shut_down = False

    def request_shutdown(self) -> None:
        """Signal shutdown in a thread-safe manner."""
        self._shutdown_requested = True
        event = self._shutdown_event
        if event is None:
            return
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                event.set()
            else:
                loop.call_soon_threadsafe(event.set)
        else:
            event.set()

    async def wait_for_shutdown(self) -> None:
        """Block until `request_shutdown()` is triggered."""
        if self._shutdown_event is None:
            self._shutdown_event = asyncio.Event()
            if self._shutdown_requested:
                self._shutdown_event.set()
        await self._shutdown_event.wait()

    async def shutdown(self) -> None:
        """Gracefully cancel jobs and release all resources (idempotent)."""
        if self._shut_down:
            return
        self._shut_down = True
        self.request_shutdown()

        try:
            await self.job_runtime.cancel("all", reason="shutdown")
        except Exception:
            logger.exception("Error cancelling jobs during shutdown")

        try:
            await self.voice_host.stop()
        except Exception:
            logger.exception("Error stopping VoiceHost during shutdown")

        try:
            self.hotkey_manager.stop_windows_hook()
        except Exception:
            logger.exception("Error stopping hotkey hook during shutdown")
        self.hotkey_manager.attach_loop(None)

        try:
            self.metrics.close()
        except Exception:
            logger.exception("Error closing LocalMetricsCollector")

        try:
            self.wiring.close()
        except Exception:
            logger.exception("Error closing HudRuntimeWiring")

        try:
            self.narrator.close()
        except Exception:
            logger.exception("Error closing Narrator")

        self.event_bus.attach_loop(None)
        self._started = False

    async def run_forever(self) -> None:
        """Start the application and run until shutdown is requested."""
        await self.start()
        try:
            await self.wait_for_shutdown()
        finally:
            await self.shutdown()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="jarvis3.app",
        description="Jarvis 3.0 — Voice + Background Jobs Runtime",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without graphical HUD (asyncio loop only).",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="Override runtime data directory (ledger, telemetry, projects, cache).",
    )
    parser.add_argument(
        "--hotkeys",
        action="store_true",
        help="Enable global Windows hotkey hook (ESC interrupt / F4 mute).",
    )
    parser.add_argument(
        "--no-mic",
        action="store_true",
        help="Disable microphone capture loop.",
    )
    parser.add_argument(
        "--hud-mode",
        choices=["island", "full"],
        default="island",
        help="Graphical HUD mode: floating Dynamic Island ('island', default) or full window ('full').",
    )
    return parser.parse_args(argv)


async def _run_headless(args: argparse.Namespace) -> int:
    app = JarvisApp(
        data_dir=args.data_dir,
        enable_hotkeys=bool(args.hotkeys),
        enable_mic_loop=not bool(args.no_mic),
    )
    await app.run_forever()
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for Jarvis 3.0 (`--headless` or GUI mode)."""
    args = _parse_args(argv)

    if not args.headless:
        try:
            hud_module = importlib.import_module("jarvis3.hud.main_window")
            launcher = getattr(hud_module, "launch_hud", None)
        except Exception as exc:
            logger.warning(
                "HUD module unavailable (%s); falling back to headless mode.",
                exc,
            )
            launcher = None

        if callable(launcher):
            return int(launcher(args, mode=args.hud_mode))

        logger.warning(
            "HUD launcher `launch_hud` not configured in jarvis3.hud.main_window; "
            "running in headless mode."
        )

    try:
        return asyncio.run(_run_headless(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
