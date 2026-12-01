"""One config for the whole app, read from a single .env.

Each page has its own block of settings (different API, different endpoints).
Nothing fails at import time: a page whose credentials are missing just reports
what is missing, so you can use one page without configuring the other.

New names are MAILER_* and SEGMENT_*. The variable names from the two original
projects are still accepted as fallbacks.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(*names: str, default: str = "") -> str:
    """First non-empty value among the given env var names."""
    for n in names:
        v = os.getenv(n)
        if v is not None and v.strip() != "":
            return v.strip()
    return default


def _int(*names: str, default: int) -> int:
    raw = _env(*names)
    try:
        return int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{names[0]} must be a whole number, got {raw!r}") from None


def _bool(*names: str, default: bool = False) -> bool:
    raw = _env(*names).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


# ───────────────────────── Template Mailer ─────────────────────────


@dataclass(frozen=True)
class MailerConfig:
    base_url: str
    workflow_id: str
    client_id: str
    client_secret: str
    poll_initial: int
    poll_max: int
    poll_timeout: int
    templates_dir: Path
    segments_dir: Path
    output_dir: Path
    stub_mode: bool

    def missing(self) -> list[str]:
        if self.stub_mode:
            return []
        pairs = [
            ("MAILER_BASE_URL", self.base_url),
            ("MAILER_WORKFLOW_ID", self.workflow_id),
            ("MAILER_CLIENT_ID", self.client_id),
            ("MAILER_CLIENT_SECRET", self.client_secret),
        ]
        return [n for n, v in pairs if not v]

    @property
    def invoke_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/exports/rest-api/{self.workflow_id}/jobs"

    def status_url(self, run_id: str) -> str:
        return f"{self.base_url.rstrip('/')}/exports/rest-api/{self.workflow_id}/jobs/{run_id}"

    @property
    def headers(self) -> dict[str, str]:
        return {
            "x-client-id": self.client_id,
            "x-client-secret": self.client_secret,
            "Content-Type": "application/json",
        }


# ───────────────────────── Segment Builder ─────────────────────────


@dataclass(frozen=True)
class SegmentConfig:
    api_url: str
    status_base_url: str
    client_id: str
    client_secret: str
    wait_seconds: int
    max_wait_minutes: int
    timeout_seconds: int
    max_retries: int
    runs_dir: Path
    node_by_agent: dict[str, str] = field(default_factory=dict)
    stub_mode: bool = False

    def missing(self) -> list[str]:
        if self.stub_mode:
            return []
        pairs = [
            ("SEGMENT_API_URL", self.api_url),
            ("SEGMENT_STATUS_URL", self.status_base_url),
            ("SEGMENT_CLIENT_ID", self.client_id),
            ("SEGMENT_CLIENT_SECRET", self.client_secret),
        ]
        return [n for n, v in pairs if not v]

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-client-id": self.client_id,
            "x-client-secret": self.client_secret,
        }


# ───────────────────────── Whole app ─────────────────────────


@dataclass(frozen=True)
class Config:
    mailer: MailerConfig
    segments: SegmentConfig
    server_host: str
    server_port: int
    root: Path
    web_dir: Path


def load_config() -> Config:
    stub_all = _bool("STUB_MODE")

    mailer = MailerConfig(
        base_url=_env("MAILER_BASE_URL", "WORKFLOW_BASE_URL"),
        workflow_id=_env("MAILER_WORKFLOW_ID", "WORKFLOW_ID"),
        client_id=_env("MAILER_CLIENT_ID", "X_CLIENT_ID"),
        client_secret=_env("MAILER_CLIENT_SECRET", "X_CLIENT_SECRET"),
        poll_initial=_int("MAILER_POLL_INITIAL_INTERVAL", "POLL_INITIAL_INTERVAL", default=10),
        poll_max=_int("MAILER_POLL_MAX_INTERVAL", "POLL_MAX_INTERVAL", default=60),
        poll_timeout=_int("MAILER_POLL_TIMEOUT", "POLL_TIMEOUT", default=2400),
        templates_dir=ROOT / _env("TEMPLATES_DIR", default="templates"),
        segments_dir=ROOT / _env("SEGMENTS_DIR", default="segments_docs"),
        output_dir=ROOT / _env("OUTPUT_DIR", default="output"),
        stub_mode=_bool("MAILER_STUB_MODE", default=stub_all),
    )

    node_by_agent = {
        "professional": _env("SEGMENT_NODE_PROFESSIONAL", default="agent"),
        "witty": _env("SEGMENT_NODE_WITTY", default="agent_1"),
        "warm": _env("SEGMENT_NODE_WARM", default="agent_2"),
        "custom": _env("SEGMENT_NODE_CUSTOM", default="agent_3"),
    }
    segments = SegmentConfig(
        api_url=_env("SEGMENT_API_URL", "WORKFLOW_API_URL"),
        status_base_url=_env("SEGMENT_STATUS_URL", "WORKFLOW_STATUS_URL"),
        client_id=_env("SEGMENT_CLIENT_ID", "WORKFLOW_CLIENT_ID"),
        client_secret=_env("SEGMENT_CLIENT_SECRET", "WORKFLOW_CLIENT_SECRET"),
        wait_seconds=_int("SEGMENT_WAIT_SECONDS", default=15),
        max_wait_minutes=_int("SEGMENT_MAX_WAIT_MINUTES", default=30),
        timeout_seconds=_int("SEGMENT_TIMEOUT_SECONDS", default=60),
        max_retries=_int("SEGMENT_MAX_RETRIES", default=3),
        runs_dir=ROOT / _env("EMAIL_RUNS_DIR", default="email_runs"),
        node_by_agent=node_by_agent,
        stub_mode=_bool("SEGMENT_STUB_MODE", default=stub_all),
    )

    return Config(
        mailer=mailer,
        segments=segments,
        server_host=_env("SERVER_HOST", default="127.0.0.1"),
        server_port=_int("SERVER_PORT", default=8000),
        root=ROOT,
        web_dir=ROOT / "web",
    )
