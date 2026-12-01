"""
Segments live under segments_docs/<segment_id>.json with shape:
  { "id": "...", "name": "...", "info": "free text: who they are, tone..." }

The agent now receives `info` directly in the request, so the segments
knowledge base attachment is no longer required on the agent.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Segment:
    id: str
    name: str
    info: str

    def to_public_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "info": self.info}


class SegmentRegistry:
    def __init__(self, segments_dir: Path):
        self.dir = segments_dir
        self._by_id: dict[str, Segment] = {}
        self.reload()

    def reload(self) -> None:
        self._by_id.clear()
        if not self.dir.exists():
            return
        for path in sorted(self.dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                seg = Segment(
                    id=data.get("id", path.stem),
                    name=data.get("name", path.stem),
                    info=data.get("info", ""),
                )
                self._by_id[seg.id] = seg
            except Exception as exc:  # noqa: BLE001
                print(f"[segments] skipped {path.name}: {exc}")

    def list(self) -> list[Segment]:
        return list(self._by_id.values())

    def get(self, segment_id: str) -> Segment:
        if segment_id not in self._by_id:
            raise KeyError(f"Unknown segment_id: {segment_id}")
        return self._by_id[segment_id]
