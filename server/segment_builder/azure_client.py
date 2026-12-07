"""
Segment Builder content generation — Azure OpenAI only. No external
workflow platform is used any more: the aggregated, anonymised brief built
by `core.build_brief` / `core.build_payload` is sent straight to an
Azure OpenAI-compatible deployment, and the model's reply becomes the
segment's `info` text that gets saved into segments_docs/segments.json.

Required in .env: MODEL_ENDPOINT, api_version, APIVERSION,
AZURE_OPENAI_API_KEY, SERVICE_LINE, BRAND, PROJECT, DEPLOYMENT.
Optional: CHAT_MODEL_NAME (used instead of DEPLOYMENT when set),
TEMPERATURE, MAX_OUTPUT_TOKENS.

`api_version` is passed to the AzureOpenAI SDK at client construction time.
`APIVERSION` is a *different* value sent as the `api-version` request
header, alongside x-service-line / x-brand / x-project /
Ocp-Apim-Subscription-Key, on every call.
"""
from __future__ import annotations

import json
import os
from typing import Any

try:
    from openai import AzureOpenAI
except ImportError:  # pragma: no cover - surfaced as a clear config error instead
    AzureOpenAI = None  # type: ignore[assignment,misc]

REQUIRED_VARS = [
    "MODEL_ENDPOINT",
    "api_version",
    "APIVERSION",
    "AZURE_OPENAI_API_KEY",
    "SERVICE_LINE",
    "BRAND",
    "PROJECT",
    "DEPLOYMENT",
]

AGENT_TONE_PROMPTS = {
    "professional": "Formal, precise, polished.",
    "witty": "Slick, clever, a little funny.",
    "warm": "Friendly, conversational, empathetic.",
}

SYSTEM_PROMPT = (
    "You are a senior CRM strategist at a hot-chocolate brand called MELTI. "
    "You are given an aggregated, anonymised statistical brief describing one "
    "customer segment (counts and top answers only — no names, no exact ages, "
    "no individual records). Your job is to turn that brief into a short, "
    "reusable segment profile that a marketing copywriter (human or AI) will "
    "read before writing every email to this segment.\n\n"
    "Respond ONLY with a JSON object of the shape {\"info\": \"<text>\"}. "
    "The text must be a single dense paragraph of 120-180 words covering, in "
    "prose (not bullet points): who this segment is, what they value, the tone "
    "to use when writing to them, 2-3 things to mention, and 1-2 things to "
    "avoid. Never include numbers, exact ages, incomes, locations, or any "
    "health/medical information, even if present in the brief."
)


class AzureConfigError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def missing_vars() -> list[str]:
    return [name for name in REQUIRED_VARS if not _env(name)]


def _deployment() -> str:
    return _env("CHAT_MODEL_NAME") or _env("DEPLOYMENT")


def _temperature() -> float:
    raw = _env("TEMPERATURE", "0.7")
    try:
        return float(raw)
    except ValueError:
        return 0.7


def _max_tokens() -> int:
    raw = _env("MAX_OUTPUT_TOKENS", "2000")
    try:
        configured = int(raw)
        # Reasoning models consume part of the completion budget before
        # returning visible text.  Keep enough room for the JSON response.
        return max(2000, configured)
    except ValueError:
        return 2000


def _client() -> "AzureOpenAI":
    if AzureOpenAI is None:
        raise AzureConfigError(
            "The 'openai' package is not installed. Run: pip install openai"
        )
    missing = missing_vars()
    if missing:
        raise AzureConfigError(
            f"Azure OpenAI is not configured. Missing in .env: {', '.join(missing)}"
        )
    api_key = _env("AZURE_OPENAI_API_KEY")
    return AzureOpenAI(
        azure_endpoint=_env("MODEL_ENDPOINT"),
        api_key=api_key,
        api_version=_env("api_version"),
        default_headers={
            "x-service-line": _env("SERVICE_LINE"),
            "x-brand": _env("BRAND"),
            "x-project": _env("PROJECT"),
            "Content-Type": "application/json",
            "Cache-Control": "no-cache",
            "Ocp-Apim-Subscription-Key": api_key,
            "api-version": _env("APIVERSION"),
        },
    )


def _tone_instruction(agent_id: str, custom_instructions: str | None) -> str:
    if agent_id == "custom":
        text = (custom_instructions or "").strip()
        if not text:
            raise ValueError("Enter custom instructions, or choose a predefined agent.")
        return f"Write using these custom instructions for tone and focus: {text}"
    return f"Tone: {AGENT_TONE_PROMPTS.get(agent_id, AGENT_TONE_PROMPTS['professional'])}"


def _stub_info(payload: dict[str, Any], agent_id: str) -> str:
    seg = payload.get("brief", {}).get("segment", {})
    name = seg.get("name", "this segment")
    size = seg.get("size", "?")
    return (
        f"[stub] {name} is a segment of about {size} respondents. Azure OpenAI was not "
        f"called because stub mode is on (or AZURE_OPENAI_API_KEY is missing). This "
        f"placeholder stands in for the '{agent_id}' tone profile that would otherwise be "
        "generated from the aggregated brief — ingredients, tone notes and dos/don'ts would "
        "appear here once real credentials are added to .env."
    )


def generate_segment_info(
    payload: dict[str, Any],
    agent_id: str = "professional",
    custom_instructions: str | None = None,
    stub_mode: bool = False,
) -> str:
    """payload is the brief wrapper built by core.build_payload(): the JSON
    brief in the same shape previously sent to the external workflow. Returns
    the generated `info` paragraph for this segment."""
    if stub_mode:
        return _stub_info(payload, agent_id)

    tone_line = _tone_instruction(agent_id, custom_instructions)
    client = _client()
    deployment = _deployment()

    user_content = (
        "Aggregated segment brief (JSON):\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"{tone_line}\n"
        "Write the segment's `info` paragraph now, following the system instructions exactly."
    )

    response = client.chat.completions.create(
        model=deployment,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        temperature=_temperature(),
        max_completion_tokens=_max_tokens(),
        response_format={"type": "json_object"},
    )
    if not response.choices:
        raise AzureConfigError("Azure OpenAI returned no choices.")

    choice = response.choices[0]
    raw = (choice.message.content or "").strip()
    if not raw:
        finish_reason = getattr(choice, "finish_reason", None)
        usage = getattr(response, "usage", None)
        raise AzureConfigError(
            "Azure OpenAI returned an empty response "
            f"(finish_reason={finish_reason or 'unknown'}, "
            f"completion_tokens={getattr(usage, 'completion_tokens', 'unknown')})."
        )
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    info = data.get("info") if isinstance(data, dict) else None
    if not info:
        info = next(
            (v for v in data.values() if isinstance(v, str) and v.strip()),
            raw,
        ) if isinstance(data, dict) else raw
    return str(info).strip()
