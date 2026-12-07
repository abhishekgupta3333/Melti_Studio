"""
Segments live in ONE file: segments_docs/segments.json

Shape:
  {
    "homebodies_price_conscious": { "name": "Homebodies / Price-Conscious", "info": "..." },
    "health_watchers":            { "name": "Health Watchers", "info": "..." },
    ...
  }

The dict key IS the segment id, so the id is never stored twice (no separate
"id" field inside each entry). The Template Mailer page reads this file to
list segments; the Segment Builder page writes to it (via `save()`) after it
generates a segment's `info` text with Azure OpenAI.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def slugify(value: str, max_len: int = 80) -> str:
    s = (value or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:max_len] or "segment"


@dataclass
class Segment:
    id: str
    name: str
    info: str

    def to_public_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "info": self.info}


class SegmentRegistry:
    """Reads/writes the single segments.json file. Thread-safe."""

    FILE_NAME = "segments.json"

    def __init__(self, segments_dir: Path):
        self.dir = segments_dir
        self.path = segments_dir / self.FILE_NAME
        self._lock = threading.Lock()
        self._by_id: dict[str, Segment] = {}
        self.reload()

    # ---------- internal ----------

    def _read_raw(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:  # noqa: BLE001
            print(f"[segments] could not read {self.path}: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    def _write_raw(self, raw: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    # ---------- public ----------

    def reload(self) -> None:
        with self._lock:
            raw = self._read_raw()
            by_id: dict[str, Segment] = {}
            for seg_id, value in raw.items():
                if not isinstance(value, dict):
                    continue
                by_id[seg_id] = Segment(
                    id=seg_id,
                    name=value.get("name", seg_id),
                    info=value.get("info", ""),
                )
            self._by_id = by_id

    def list(self) -> list[Segment]:
        return list(self._by_id.values())

    def get(self, segment_id: str) -> Segment:
        if segment_id not in self._by_id:
            raise KeyError(f"Unknown segment_id: {segment_id}")
        return self._by_id[segment_id]

    def save(self, name: str, info: str, segment_id: str | None = None) -> Segment:
        """Create or overwrite one entry and persist the whole file.

        The id is derived from the name (slugified) unless one is given
        explicitly, so "name" is still the only thing a human ever types —
        there is no separate id to keep in sync with it.
        """
        with self._lock:
            raw = self._read_raw()
            seg_id = segment_id or slugify(name)
            raw[seg_id] = {"name": name, "info": info}
            self._write_raw(raw)
            seg = Segment(id=seg_id, name=name, info=info)
            self._by_id[seg_id] = seg
            return seg

    def delete(self, segment_id: str) -> bool:
        with self._lock:
            raw = self._read_raw()
            if segment_id not in raw:
                return False
            del raw[segment_id]
            self._write_raw(raw)
            self._by_id.pop(segment_id, None)
            return True
