"""Adapter & Team Registry with lazy instantiation and healthcheck failover."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import yaml

from jarvis3.jobs.contracts import BaseAdapter, HealthStatus

AdapterFactory = Callable[[dict[str, Any]], BaseAdapter] | Callable[[], BaseAdapter]


class AdapterRegistryError(RuntimeError):
    """Base error raised by AdapterRegistry."""


class TeamNotFoundError(AdapterRegistryError, KeyError):
    """Raised when a requested team or adapter name is not registered."""


class AdapterUnavailableError(AdapterRegistryError):
    """Raised when all candidate adapters for a team fail healthcheck."""

    def __init__(
        self,
        team_name: str,
        reasons: dict[str, str] | None = None,
        primary_adapter: BaseAdapter | None = None,
    ) -> None:
        self.team_name = team_name
        self.reasons = reasons or {}
        self.primary_adapter = primary_adapter
        detail = ", ".join(f"{k}={v}" for k, v in self.reasons.items()) or "unavailable"
        super().__init__(f"No available adapter for team '{team_name}': {detail}")


def _call_factory(factory: AdapterFactory, config: dict[str, Any]) -> BaseAdapter:
    """Invoke a factory accepting either (config) or () arguments."""
    try:
        return factory(config)  # type: ignore[misc]
    except TypeError:
        return factory()  # type: ignore[misc]


class AdapterRegistry:
    """Loads team routing from YAML/dict, instantiates adapters lazily, and routes with failover."""

    def __init__(self, config: Path | str | dict[str, Any] | None = None) -> None:
        self._defaults: dict[str, Any] = {}
        self._teams: dict[str, dict[str, Any]] = {}
        self._core_adapters: dict[str, dict[str, Any]] = {}
        self._factories: dict[str, AdapterFactory] = {}
        self._instances: dict[str, BaseAdapter] = {}

        if config is not None:
            self.load_config(config)

    def load_config(self, config: Path | str | dict[str, Any]) -> None:
        """Load team definitions from a YAML file path or dictionary."""
        if isinstance(config, (str, Path)):
            path = Path(config)
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        elif isinstance(config, dict):
            data = config
        else:
            raise TypeError(f"Unsupported config type: {type(config)!r}")

        self._defaults = dict(data.get("defaults") or {})
        teams = data.get("teams") or {}
        core = data.get("core_adapters") or {}
        for name, cfg in teams.items():
            self._teams[str(name)] = dict(cfg or {})
        for name, cfg in core.items():
            self._core_adapters[str(name)] = dict(cfg or {})

    def register_factory(self, adapter_name: str, factory: AdapterFactory) -> None:
        """Register a lazy factory for an adapter name."""
        self._factories[adapter_name] = factory
        self._instances.pop(adapter_name, None)

    def register_instance(self, adapter_name: str, adapter: BaseAdapter) -> None:
        """Register an already-instantiated adapter."""
        self._instances[adapter_name] = adapter

    def register_team(
        self,
        team_name: str,
        *,
        primary: str,
        secondary: str | None = None,
        fallback: str | None = None,
        enabled: bool = True,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Programmatically declare or override a team routing entry."""
        entry: dict[str, Any] = {"enabled": enabled, "primary": primary}
        if secondary:
            entry["secondary"] = secondary
        if fallback:
            entry["fallback"] = fallback
        if extra:
            entry.update(extra)
        self._teams[team_name] = entry

    @property
    def defaults(self) -> dict[str, Any]:
        return dict(self._defaults)

    def get_team_config(self, team_name: str) -> dict[str, Any]:
        if team_name in self._teams:
            return dict(self._teams[team_name])
        if team_name in self._core_adapters:
            return dict(self._core_adapters[team_name])
        return {}

    def is_instantiated(self, adapter_name: str) -> bool:
        """Return True if the adapter has already been instantiated."""
        return adapter_name in self._instances

    def _candidate_names(self, team_name: str) -> list[str]:
        cfg = self.get_team_config(team_name)
        candidates: list[str] = []
        if cfg:
            for key in ("adapter", "primary", "secondary", "fallback"):
                val = cfg.get(key)
                if isinstance(val, str) and val and val not in candidates:
                    candidates.append(val)
            if not candidates and (team_name in self._instances or team_name in self._factories):
                candidates.append(team_name)
        elif team_name in self._instances or team_name in self._factories:
            candidates.append(team_name)
        return candidates

    def _get_or_create(self, adapter_name: str, team_cfg: dict[str, Any]) -> BaseAdapter | None:
        if adapter_name in self._instances:
            return self._instances[adapter_name]
        factory = self._factories.get(adapter_name)
        if factory is None:
            return None
        instance = _call_factory(factory, team_cfg)
        self._instances[adapter_name] = instance
        return instance

    async def resolve(
        self,
        team_name: str,
        *,
        require_healthy: bool = True,
    ) -> BaseAdapter:
        """Resolve a team name to an adapter, failing over from primary to secondary/fallback."""
        team_cfg = self.get_team_config(team_name)
        candidates = self._candidate_names(team_name)
        if not candidates:
            if team_cfg and team_cfg.get("enabled", True) is False:
                raise AdapterUnavailableError(
                    team_name=team_name,
                    reasons={team_name: "disabled"},
                )
            raise TeamNotFoundError(f"Unknown team or adapter: '{team_name}'")

        if team_cfg and team_cfg.get("enabled", True) is False:
            first_adapter = self._get_or_create(candidates[0], team_cfg)
            if first_adapter is not None:
                try:
                    health: HealthStatus = await first_adapter.healthcheck()
                except Exception:  # pragma: no cover - defensive
                    health = HealthStatus(status="unavailable", reason="disabled")
                reason = health.reason or health.status
                if "slot_reserved" in reason:
                    raise AdapterUnavailableError(
                        team_name=team_name,
                        reasons={candidates[0]: reason},
                        primary_adapter=first_adapter,
                    )
            raise AdapterUnavailableError(
                team_name=team_name,
                reasons={team_name: "disabled"},
            )

        reasons: dict[str, str] = {}
        first_adapter: BaseAdapter | None = None

        for candidate in candidates:
            adapter = self._get_or_create(candidate, team_cfg)
            if adapter is None:
                reasons[candidate] = "not_registered"
                continue
            if first_adapter is None:
                first_adapter = adapter

            if not require_healthy:
                return adapter

            try:
                health: HealthStatus = await adapter.healthcheck()
            except Exception as exc:  # pragma: no cover - defensive
                reasons[candidate] = f"healthcheck_error:{exc}"
                continue

            if health.is_available:
                return adapter
            reasons[candidate] = health.reason or health.status

        raise AdapterUnavailableError(
            team_name=team_name,
            reasons=reasons,
            primary_adapter=first_adapter,
        )

    def list_slots(self) -> list[dict[str, Any]]:
        """List all configured teams, core adapters, and directly registered adapters."""
        slots: list[dict[str, Any]] = []
        seen: set[str] = set()

        for name, cfg in self._teams.items():
            seen.add(name)
            candidates = self._candidate_names(name)
            slots.append(
                {
                    "name": name,
                    "kind": "team",
                    "enabled": bool(cfg.get("enabled", True)),
                    "adapter": cfg.get("adapter", ""),
                    "primary": cfg.get("primary", cfg.get("primary_backend", "")),
                    "secondary": cfg.get("secondary", ""),
                    "fallback": cfg.get("fallback", cfg.get("fallback_backend", "")),
                    "job_type": cfg.get("job_type", ""),
                    "candidates": candidates,
                    "registered": any(
                        c in self._instances or c in self._factories for c in candidates
                    ),
                }
            )

        for name, cfg in self._core_adapters.items():
            if name in seen:
                continue
            seen.add(name)
            slots.append(
                {
                    "name": name,
                    "kind": "core_adapter",
                    "enabled": bool(cfg.get("enabled", True)),
                    "adapter": name,
                    "primary": name,
                    "secondary": "",
                    "fallback": "",
                    "job_type": cfg.get("transport", ""),
                    "candidates": [name],
                    "registered": name in self._instances or name in self._factories,
                }
            )

        for name in sorted(set(self._instances) | set(self._factories)):
            if name in seen:
                continue
            slots.append(
                {
                    "name": name,
                    "kind": "direct",
                    "enabled": True,
                    "adapter": name,
                    "primary": name,
                    "secondary": "",
                    "fallback": "",
                    "job_type": "",
                    "candidates": [name],
                    "registered": True,
                }
            )

        return slots
