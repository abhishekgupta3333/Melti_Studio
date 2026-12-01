"""Fill {{PLACEHOLDER}} tokens in any template HTML.

Literal replace per declared key. If a value is None it becomes an empty
string. Any token still present after the fill is left alone (so a later
person-level pass can fill it).
"""
from __future__ import annotations

import re
from pathlib import Path

from .templates_registry import PLACEHOLDER_RE, Template, _strip_comments


def _slug(value: str, max_len: int = 80) -> str:
    s = (value or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:max_len] or "untitled"


def fill_html(html: str, values: dict[str, str]) -> str:
    out = html
    for key, val in values.items():
        token = "{{" + key + "}}"
        out = out.replace(token, "" if val is None else str(val))
    return out


def preview_values(tpl: Template) -> dict[str, str]:
    """
    Values used for the 'Preview template' modal: sample_values for the
    AI slots, defaults for system slots, and a friendly placeholder for
    person slots so the preview looks complete.
    """
    merged: dict[str, str] = {}
    # start from defaults so system placeholders (URLs, images) are set
    merged.update(tpl.defaults)
    # sample AI content
    merged.update(tpl.sample_values)
    # person fields: friendly fallback so preview reads naturally
    for p in tpl.person_placeholders:
        merged.setdefault(p, "there")
    return merged


def output_path(output_dir: Path, segment_id: str, template_id: str, email_purpose: str) -> Path:
    """
    output/<segment>/<template>/<purpose>.html
    Same (segment, template, purpose) → same file, overwritten.
    Different purpose → new file next to it.
    """
    folder = output_dir / _slug(segment_id) / _slug(template_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{_slug(email_purpose)}.html"


def remaining_tokens(html: str) -> list[str]:
    return sorted({m.group(1) for m in PLACEHOLDER_RE.finditer(_strip_comments(html))})
