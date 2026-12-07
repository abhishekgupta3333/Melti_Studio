"""
Templates live three folders deep:

    templates/<Group>/<Subgroup>/<template_id>/
        ├── template.html   (the raw HTML with {{PLACEHOLDER}} tokens)
        └── meta.json       (name, description, which placeholders are AI/person/
                             system, hints for the agent, defaults, sample values)

  <Group>     — major heading shown on the Template Mailer page (e.g. "Lifestyle Emails")
  <Subgroup>  — sub heading under it (e.g. "Narrative Stories")
  <template_id> — the template itself (e.g. "classic_story")

Adding a new template: drop a new folder three levels deep with these two
files (reuse an existing Group/Subgroup to add it under the same headings).
Removing one: delete the folder. Nothing else to change.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_. -]+?)\s*\}\}")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _strip_comments(html: str) -> str:
    """Drop HTML comments before scanning for placeholders — people often
    put literal {{EXAMPLE}} tokens inside <!-- agent instructions --> blocks."""
    return _COMMENT_RE.sub("", html)


@dataclass
class Template:
    id: str
    name: str
    description: str
    group: str
    subgroup: str
    html: str
    ai_placeholders: list[str]
    person_placeholders: list[str]
    system_placeholders: list[str]
    placeholder_hints: dict[str, str]
    defaults: dict[str, str]
    sample_values: dict[str, str]

    def to_public_dict(self) -> dict[str, Any]:
        """Shape sent to the frontend — excludes the HTML body for the list view."""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "group": self.group,
            "subgroup": self.subgroup,
            "ai_placeholders": self.ai_placeholders,
            "person_placeholders": self.person_placeholders,
            "system_placeholders": self.system_placeholders,
            "placeholder_hints": self.placeholder_hints,
        }

    def all_placeholders_in_html(self) -> set[str]:
        return {m.group(1) for m in PLACEHOLDER_RE.finditer(_strip_comments(self.html))}


def _load_one(folder: Path, group: str, subgroup: str) -> Template:
    meta_path = folder / "meta.json"
    html_path = folder / "template.html"
    if not meta_path.exists() or not html_path.exists():
        raise FileNotFoundError(
            f"Template folder {folder} must contain meta.json and template.html"
        )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    html = html_path.read_text(encoding="utf-8")
    tpl = Template(
        id=meta.get("id", folder.name),
        name=meta.get("name", folder.name),
        description=meta.get("description", ""),
        group=meta.get("group", group),
        subgroup=meta.get("subgroup", subgroup),
        html=html,
        ai_placeholders=list(meta.get("ai_placeholders", [])),
        person_placeholders=list(meta.get("person_placeholders", [])),
        system_placeholders=list(meta.get("system_placeholders", [])),
        placeholder_hints=dict(meta.get("placeholder_hints", {})),
        defaults=dict(meta.get("defaults", {})),
        sample_values=dict(meta.get("sample_values", {})),
    )
    # Sanity check: warn if meta's AI placeholders aren't actually in the HTML.
    found = tpl.all_placeholders_in_html()
    declared = set(tpl.ai_placeholders) | set(tpl.person_placeholders) | set(tpl.system_placeholders)
    missing = declared - found
    extra = found - declared
    if missing:
        print(f"[templates] WARNING {tpl.id}: declared but not in HTML: {sorted(missing)}")
    if extra:
        print(f"[templates] WARNING {tpl.id}: in HTML but not declared: {sorted(extra)}")
    return tpl


class TemplateRegistry:
    def __init__(self, templates_dir: Path):
        self.dir = templates_dir
        self._by_id: dict[str, Template] = {}
        self.reload()

    def reload(self) -> None:
        """Walk templates/<Group>/<Subgroup>/<template_id>/ three levels deep."""
        self._by_id.clear()
        if not self.dir.exists():
            return
        for group_dir in sorted(self.dir.iterdir()):
            if not group_dir.is_dir():
                continue
            for subgroup_dir in sorted(group_dir.iterdir()):
                if not subgroup_dir.is_dir():
                    continue
                for tpl_dir in sorted(subgroup_dir.iterdir()):
                    if tpl_dir.is_dir() and (tpl_dir / "meta.json").exists():
                        try:
                            tpl = _load_one(tpl_dir, group=group_dir.name, subgroup=subgroup_dir.name)
                            self._by_id[tpl.id] = tpl
                        except Exception as exc:  # noqa: BLE001
                            print(f"[templates] skipped {tpl_dir}: {exc}")

    def list(self) -> list[Template]:
        return list(self._by_id.values())

    def get(self, template_id: str) -> Template:
        if template_id not in self._by_id:
            raise KeyError(f"Unknown template_id: {template_id}")
        return self._by_id[template_id]
