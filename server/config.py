"""One config for the whole app, read from a single .env.

Each page has its own block of settings (different API, different endpoints).
Nothing fails at import time: a page whose credentials are missing just reports
what is missing, so you can use one page without configuring the other.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .segment_builder.azure_client import missing_vars as _azure_missing_vars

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
#
# The Segment Builder page no longer calls an external workflow platform.
# It calls Azure OpenAI directly (server/segment_builder/azure_client.py) to
# turn an aggregated respondent brief into a segment's `info` text, and it
# calls Brevo's contacts/import endpoint (server/mailer/brevo_contacts.py) to
# create a Brevo list for the filtered respondents. SegmentConfig.missing()
# reports whichever of those two integrations is not configured.


@dataclass(frozen=True)
class SegmentConfig:
    stub_mode: bool = False

    def missing(self) -> list[str]:
        if self.stub_mode:
            return []
        missing = list(_azure_missing_vars())
        if not os.getenv("BREVO_API_KEY", "").strip():
            missing.append("BREVO_API_KEY")
        return missing


# ───────────────────────── Brevo Campaign ─────────────────────────


@dataclass(frozen=True)
class BrevoCampaignConfig:
    campaign_list_id: str
    shared_template_id: str

    def missing(self) -> list[str]:
        missing = []
        for name, value in (
            ("BREVO_CAMPAIGN_LIST_ID", self.campaign_list_id),
            ("BREVO_SHARED_TEMPLATE_ID", self.shared_template_id),
        ):
            try:
                configured_id = int(value)
            except ValueError:
                configured_id = 0
            if configured_id <= 0:
                missing.append(name)
        if not os.getenv("BREVO_API_KEY", "").strip():
            missing.append("BREVO_API_KEY")
        return missing


# ───────────────────────── Whole app ─────────────────────────


@dataclass(frozen=True)
class Config:
    mailer: MailerConfig
    segments: SegmentConfig
    brevo_campaign: BrevoCampaignConfig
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

    segments = SegmentConfig(
        stub_mode=_bool("SEGMENT_STUB_MODE", default=stub_all),
    )

    brevo_campaign = BrevoCampaignConfig(
        campaign_list_id=_env("BREVO_CAMPAIGN_LIST_ID"),
        shared_template_id=_env("BREVO_SHARED_TEMPLATE_ID"),
    )

    return Config(
        mailer=mailer,
        segments=segments,
        brevo_campaign=brevo_campaign,
        server_host=_env("SERVER_HOST", default="127.0.0.1"),
        server_port=_int("SERVER_PORT", default=8000),
        root=ROOT,
        web_dir=ROOT / "web",
    )
