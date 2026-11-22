"""Google Calendar v3 helper (opt-in incremental scope: calendar.events)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from jarvis3.google.config import calendar_config, load_google_config

BuildService = Callable[[Any], Any]


@dataclass
class CalendarEvent:
    event_id: str
    summary: str
    start: str
    end: str
    location: str = ""
    description: str = ""
    html_link: str = ""
    timezone: str = "America/Sao_Paulo"


def _compute_end_iso(start: str, duration_min: int) -> str:
    """Compute ``start + duration_min`` preserving ISO format and timezone offset."""
    raw = str(start).strip()
    z_suffix = raw.endswith("Z")
    parse_str = f"{raw[:-1]}+00:00" if z_suffix else raw
    dt = datetime.fromisoformat(parse_str)
    end_dt = dt + timedelta(minutes=duration_min)
    out = end_dt.isoformat()
    if z_suffix and out.endswith("+00:00"):
        return f"{out[:-6]}Z"
    return out


def _extract_time_value(raw: Any) -> tuple[str, str | None]:
    if isinstance(raw, dict):
        val = raw.get("dateTime") or raw.get("date") or ""
        tz = raw.get("timeZone")
        return str(val), (str(tz) if tz else None)
    if raw is None:
        return "", None
    return str(raw), None


def _parse_event(
    item: dict[str, Any],
    *,
    default_tz: str,
    fallback_summary: str = "",
    fallback_start: str = "",
    fallback_end: str = "",
    fallback_location: str = "",
    fallback_description: str = "",
) -> CalendarEvent:
    start_val, start_tz = _extract_time_value(item.get("start"))
    end_val, end_tz = _extract_time_value(item.get("end"))
    tz = start_tz or end_tz or default_tz
    return CalendarEvent(
        event_id=str(item.get("id") or ""),
        summary=str(item.get("summary") or fallback_summary),
        start=start_val or fallback_start,
        end=end_val or fallback_end,
        location=str(item.get("location") or fallback_location),
        description=str(item.get("description") or fallback_description),
        html_link=str(item.get("htmlLink") or ""),
        timezone=tz,
    )


class CalendarClient:
    """Thin Google Calendar v3 wrapper. Inject ``service`` for offline tests."""

    def __init__(
        self,
        *,
        credentials: Any | None = None,
        service: Any | None = None,
        cfg: dict[str, Any] | None = None,
        build_service: BuildService | None = None,
    ) -> None:
        self._cfg = cfg if cfg is not None else load_google_config()
        self._cal_cfg = calendar_config(self._cfg)
        self._credentials = credentials
        self._service = service
        self._build_service = build_service

    def _api(self) -> Any:
        if self._service is not None:
            return self._service
        if self._credentials is None:
            raise RuntimeError("CalendarClient sem credentials/service.")
        if self._build_service is not None:
            self._service = self._build_service(self._credentials)
            return self._service
        from googleapiclient.discovery import build

        self._service = build(
            "calendar", "v3", credentials=self._credentials, cache_discovery=False
        )
        return self._service

    @property
    def timezone(self) -> str:
        return str(self._cal_cfg.get("timezone") or "America/Sao_Paulo")

    @property
    def default_calendar_id(self) -> str:
        return str(self._cal_cfg.get("calendar_id") or "primary")

    @property
    def default_duration_min(self) -> int:
        return int(self._cal_cfg.get("default_duration_min") or 60)

    def list_events(
        self,
        *,
        time_min: str,
        time_max: str,
        calendar_id: str | None = None,
        max_results: int = 20,
    ) -> list[CalendarEvent]:
        api = self._api()
        cal_id = calendar_id or self.default_calendar_id
        resp = (
            api.events()
            .list(
                calendarId=cal_id,
                timeMin=time_min,
                timeMax=time_max,
                maxResults=max_results,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )
        items = (resp or {}).get("items") or []
        return [
            _parse_event(item, default_tz=self.timezone)
            for item in items
            if isinstance(item, dict)
        ]

    def create_event(
        self,
        *,
        summary: str,
        start: str,
        end: str | None = None,
        description: str = "",
        location: str = "",
        calendar_id: str | None = None,
        timezone: str | None = None,
    ) -> CalendarEvent:
        api = self._api()
        cal_id = calendar_id or self.default_calendar_id
        tz = timezone or self.timezone
        resolved_end = end if end else _compute_end_iso(start, self.default_duration_min)

        body: dict[str, Any] = {
            "summary": summary,
            "start": {"dateTime": start, "timeZone": tz},
            "end": {"dateTime": resolved_end, "timeZone": tz},
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location

        created = api.events().insert(calendarId=cal_id, body=body).execute()
        if not isinstance(created, dict):
            created = {}
        return _parse_event(
            created,
            default_tz=tz,
            fallback_summary=summary,
            fallback_start=start,
            fallback_end=resolved_end,
            fallback_location=location,
            fallback_description=description,
        )
