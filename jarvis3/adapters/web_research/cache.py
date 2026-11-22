"""Thread-safe local JSON cache with TTL and atomic writes for web_research."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path


class WebResearchCache:
    """Local disk cache keyed by ``sha256(mode|query)[:40]`` with lock-protected R/W."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        ttl_s: float = 480.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._ttl_s = float(ttl_s)
        self._clock = clock
        self._lock = threading.Lock()

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    @property
    def ttl_s(self) -> float:
        return self._ttl_s

    @staticmethod
    def cache_key(mode: str, query: str) -> str:
        raw = f"{mode.strip().lower()}|{query.strip().lower()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]

    def _entry_path(self, mode: str, query: str) -> Path:
        return self._cache_dir / f"{self.cache_key(mode, query)}.json"

    def get(self, mode: str, query: str) -> str | None:
        """Return cached text if present and within TTL, else ``None``."""
        with self._lock:
            path = self._entry_path(mode, query)
            try:
                if not path.is_file():
                    return None
                data = json.loads(path.read_text(encoding="utf-8"))
                ts = float(data.get("ts", 0.0))
                if self._clock() - ts > self._ttl_s:
                    return None
                text = data.get("text")
                return text if isinstance(text, str) and text.strip() else None
            except Exception:
                return None

    def put(self, mode: str, query: str, text: str) -> None:
        """Atomically persist *text* as UTF-8 JSON under the cache lock."""
        if not text or not text.strip():
            return

        payload = json.dumps(
            {
                "ts": self._clock(),
                "mode": mode,
                "query": query,
                "text": text,
            },
            ensure_ascii=False,
        )

        with self._lock:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            target = self._entry_path(mode, query)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=self._cache_dir,
                    prefix=".tmp_",
                    suffix=".json",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    tmp_file.write(payload)
                    tmp_file.flush()
                os.replace(tmp_path, target)
            except Exception:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise
