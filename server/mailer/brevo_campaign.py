"""Run MELTI campaigns sequentially through one shared Brevo template.

For each source segment:
  1. Generate that segment's HTML.
  2. Update the shared Brevo SMTP template.
  3. Add that segment's contacts to the Brevo automation trigger list.
  4. Wait until Brevo's transactional event API reports a `requests` event
     for every recipient, for this template, after this segment started.
  5. Only then continue to the next segment and replace the shared template.

The transactional event API does not expose workflow_id/step_id in its
email-event records. We therefore correlate by recipient email, templateId,
request event, and event timestamp. This is a send-request confirmation, not
proof that the recipient's mailbox accepted/delivered the message.
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import requests

BASE_URL = "https://api.brevo.com/v3"
BATCH_SIZE = 150
EVENT_PAGE_SIZE = 5000
DEFAULT_SEND_CONFIRM_TIMEOUT_SECONDS = 1800
DEFAULT_SEND_CONFIRM_POLL_SECONDS = 10
SHARED_TEMPLATE_LOCK = threading.Lock()
_BREVO_FIRST_NAME = "{{ contact.FIRSTNAME | default:'there' }}"
_FIRST_NAME_GREETING_RE = re.compile(
    r"\{%[-]?\s*if\s+FIRST_?NAME\s*[-]?%\}\s*"
    r"Hi\s*\{\{\s*FIRST_?NAME\s*\}\}\s*,\s*"
    r"\{%[-]?\s*else\s*[-]?%\}\s*Hello\s*,\s*"
    r"\{%[-]?\s*endif\s*[-]?%\}",
    re.IGNORECASE,
)
_FIRST_NAME_PLACEHOLDER_RE = re.compile(r"\{\{\s*FIRST_?NAME\s*\}\}", re.IGNORECASE)


class BrevoCampaignError(RuntimeError):
    pass


def _positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise BrevoCampaignError(f"{name} must be a whole number.") from None
    if value <= 0:
        raise BrevoCampaignError(f"{name} must be greater than zero.")
    return value


def _headers() -> dict[str, str]:
    key = os.getenv("BREVO_API_KEY", "").strip()
    if not key:
        raise BrevoCampaignError("BREVO_API_KEY is missing from .env")
    return {
        "api-key": key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _request(method: str, path: str, **kwargs: Any) -> Any:
    try:
        response = requests.request(
            method,
            f"{BASE_URL}{path}",
            headers=_headers(),
            timeout=60,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise BrevoCampaignError(f"Brevo connection failed: {exc}") from exc

    if response.status_code >= 400:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text
        raise BrevoCampaignError(f"Brevo API {response.status_code}: {detail}")

    if response.status_code == 204 or not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise BrevoCampaignError(
            f"Brevo returned an unexpected non-JSON response for {method} {path}."
        ) from exc


def list_brevo_lists() -> list[dict[str, Any]]:
    """Return Brevo lists with a real contact count, not totalSubscribers.

    Brevo's list summary field `totalSubscribers` is not used here. We count
    the actual contact records returned by the list-membership endpoint.
    """
    result: list[dict[str, Any]] = []
    offset, limit = 0, 50
    while True:
        body = _request(
            "GET", "/contacts/lists", params={"limit": limit, "offset": offset}
        )
        page = body.get("lists", [])
        for brevo_list in page:
            list_id = int(brevo_list["id"])
            contacts = get_list_contacts(list_id)
            # Use the number of actual contacts in the list. Do not read
            # totalSubscribers, which can be zero/stale for these lists.
            brevo_list["totalContacts"] = len(_emails_from_contacts(contacts))
        result.extend(page)
        if len(page) < limit:
            return result
        offset += limit


def get_list_contacts(list_id: int) -> list[dict[str, Any]]:
    contacts: list[dict[str, Any]] = []
    offset, limit = 0, 500
    while True:
        body = _request(
            "GET",
            f"/contacts/lists/{list_id}/contacts",
            params={"limit": limit, "offset": offset},
        )
        page = body.get("contacts", [])
        contacts.extend(page)
        if len(page) < limit:
            return contacts
        offset += limit


def _emails_from_contacts(contacts: list[dict[str, Any]]) -> list[str]:
    by_normalized: dict[str, str] = {}
    for contact in contacts:
        email = str(contact.get("email") or "").strip()
        if email:
            by_normalized[email.lower()] = email
    return sorted(by_normalized.values(), key=str.lower)


def update_shared_template(
    template_id: int, html: str, subject: str | None = None
) -> None:
    payload: dict[str, Any] = {"htmlContent": prepare_html_for_brevo(html)}
    if subject:
        payload["subject"] = subject
    _request("PUT", f"/smtp/templates/{template_id}", json=payload)


def prepare_html_for_brevo(html: str) -> str:
    """Translate the internal first-name placeholder into Brevo contact syntax."""
    html = _FIRST_NAME_GREETING_RE.sub(f"Hi {_BREVO_FIRST_NAME},", html)
    return _FIRST_NAME_PLACEHOLDER_RE.sub(_BREVO_FIRST_NAME, html)


def send_contact_event(
    contact_id: int, event_name: str, event_properties: dict[str, Any]
) -> None:
    _request(
        "POST",
        "/events",
        json={
            "event_name": event_name,
            "identifiers": {"contact_id": contact_id},
            "event_properties": event_properties,
        },
    )


def update_template_then_send_event(
    template_id: int,
    html: str,
    contact_id: int,
    recipient_email: str,
    event_properties: dict[str, Any],
    delay_seconds: int,
) -> dict[str, Any]:
    with SHARED_TEMPLATE_LOCK:
        update_shared_template(template_id, html)
        time.sleep(delay_seconds)
        started_at = datetime.now(timezone.utc)
        send_contact_event(contact_id, "email_updated", event_properties)
        return wait_for_send_requests(
            template_id=template_id,
            emails=[recipient_email],
            started_at=started_at,
            progress=lambda _message: None,
        )


def add_contacts_to_campaign_list(
    target_list_id: int, emails: list[str]
) -> tuple[int, list[str]]:
    """Add contacts in batches and verify their destination-list membership."""
    submitted_errors: list[str] = []

    for start in range(0, len(emails), BATCH_SIZE):
        batch = emails[start : start + BATCH_SIZE]
        try:
            _request(
                "POST",
                f"/contacts/lists/{target_list_id}/contacts/add",
                json={"emails": batch},
            )
        except BrevoCampaignError as exc:
            # Verify membership below. Brevo can return an error when a batch
            # includes a contact that is already present or cannot be added.
            submitted_errors.append(str(exc))

    destination_contacts = get_list_contacts(target_list_id)
    present = {
        str(contact.get("email") or "").strip().lower()
        for contact in destination_contacts
        if contact.get("email")
    }
    verified = [email for email in emails if email.lower() in present]
    missing = [email for email in emails if email.lower() not in present]

    if missing:
        detail = "; ".join(submitted_errors) if submitted_errors else "No API error was returned."
        raise BrevoCampaignError(
            f"Only {len(verified)} of {len(emails)} contacts were verified in the "
            f"campaign destination list; {len(missing)} are missing. {detail}"
        )

    return len(verified), submitted_errors


def _parse_event_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _get_request_events(
    template_id: int, started_at: datetime
) -> list[dict[str, Any]]:
    """Fetch all `requests` events for this template in the relevant date range."""
    now = datetime.now(timezone.utc)
    params_base = {
        "templateId": template_id,
        "event": "requests",
        "startDate": started_at.astimezone(timezone.utc).date().isoformat(),
        "endDate": now.date().isoformat(),
        "sort": "asc",
        "limit": EVENT_PAGE_SIZE,
    }

    events: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {**params_base, "offset": offset}
        body = _request("GET", "/smtp/statistics/events", params=params)
        page = body.get("events", []) or []
        events.extend(page)
        if len(page) < EVENT_PAGE_SIZE:
            break
        offset += len(page)

    return events


def wait_for_send_requests(
    *,
    template_id: int,
    emails: list[str],
    started_at: datetime,
    progress: Callable[[str], None],
    timeout_seconds: int | None = None,
    poll_seconds: int | None = None,
) -> dict[str, Any]:
    """Wait until every recipient has a new `requests` event for this template."""
    timeout_seconds = timeout_seconds or _positive_int_env(
        "BREVO_SEND_CONFIRM_TIMEOUT_SECONDS",
        DEFAULT_SEND_CONFIRM_TIMEOUT_SECONDS,
    )
    poll_seconds = poll_seconds or _positive_int_env(
        "BREVO_SEND_CONFIRM_POLL_SECONDS",
        DEFAULT_SEND_CONFIRM_POLL_SECONDS,
    )

    expected = {email.strip().lower() for email in emails if email.strip()}
    if not expected:
        raise BrevoCampaignError("Cannot wait for a send confirmation: no recipient emails were found.")

    deadline = time.monotonic() + timeout_seconds
    last_reported_missing = len(expected)
    confirmed: set[str] = set()

    while True:
        events = _get_request_events(template_id, started_at)
        for event in events:
            if str(event.get("event") or "").lower() != "requests":
                continue
            try:
                event_template_id = int(event.get("templateId") or 0)
            except (TypeError, ValueError):
                continue
            if event_template_id != int(template_id):
                continue

            event_time = _parse_event_datetime(event.get("date"))
            if event_time is None or event_time < started_at:
                continue

            recipient = str(event.get("email") or "").strip().lower()
            if recipient in expected:
                confirmed.add(recipient)

        missing = expected - confirmed
        if not missing:
            return {
                "confirmed": len(confirmed),
                "expected": len(expected),
                "confirmed_emails": sorted(confirmed),
            }

        remaining_seconds = deadline - time.monotonic()
        if remaining_seconds <= 0:
            sample = ", ".join(sorted(missing)[:15])
            extra = " …" if len(missing) > 15 else ""
            raise BrevoCampaignError(
                f"Timed out after {timeout_seconds} seconds waiting for Brevo `requests` "
                f"events. {len(confirmed)} of {len(expected)} recipients were confirmed; "
                f"{len(missing)} are still missing: {sample}{extra}. "
                "The next segment was not started and the shared template was not changed again."
            )

        if len(missing) != last_reported_missing:
            progress(
                f"Brevo send requests confirmed for {len(confirmed)} of {len(expected)} "
                f"recipients; waiting for {len(missing)}…"
            )
            last_reported_missing = len(missing)

        time.sleep(min(poll_seconds, max(1, remaining_seconds)))


def _preflight_campaign(
    selected_lists: list[dict[str, Any]], target_list_id: int
) -> dict[int, list[str]]:
    """Load cohorts and fail before sending if contacts overlap or are already
    in the destination list (adding them again would not reliably retrigger it).
    """
    emails_by_list: dict[int, list[str]] = {}
    owner_by_email: dict[str, str] = {}

    for item in selected_lists:
        list_id = int(item["list_id"])
        list_name = str(item.get("list_name") or list_id)
        emails = _emails_from_contacts(get_list_contacts(list_id))
        if not emails:
            raise BrevoCampaignError(f"Source list '{list_name}' has no contacts with email addresses.")
        emails_by_list[list_id] = emails

        for email in emails:
            normalized = email.lower()
            previous_owner = owner_by_email.get(normalized)
            if previous_owner:
                raise BrevoCampaignError(
                    f"The selected source lists overlap: {email} appears in both "
                    f"'{previous_owner}' and '{list_name}'. A contact should be in only "
                    "one segment for this shared-template campaign."
                )
            owner_by_email[normalized] = list_name

    destination_contacts = get_list_contacts(target_list_id)
    already_in_destination = {
        str(contact.get("email") or "").strip().lower()
        for contact in destination_contacts
        if contact.get("email")
    }
    conflicts = sorted(set(owner_by_email) & already_in_destination)
    if conflicts:
        sample = ", ".join(conflicts[:15])
        extra = " …" if len(conflicts) > 15 else ""
        raise BrevoCampaignError(
            f"{len(conflicts)} selected contacts are already in the campaign destination "
            f"list {target_list_id}: {sample}{extra}. They may not trigger the 'added to "
            "list' automation again. Remove them from the destination list only after "
            "checking that no earlier campaign is still running, then retry."
        )

    return emails_by_list


def run_campaign(
    *,
    selected_lists: list[dict[str, Any]],
    target_list_id: int,
    brevo_template_id: int,
    email_purpose: str,
    additional_instructions: str,
    templates_registry: Any,
    segments_registry: Any,
    mailer_config: Any,
    generate_email: Callable[..., dict[str, Any]],
    progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """Process each segment only after the previous segment's send requests confirm."""
    if not selected_lists:
        raise BrevoCampaignError("No source segments were selected.")

    # Preflight happens before any template update or contact enrollment.
    progress({
        "index": 0,
        "total": len(selected_lists),
        "message": "Checking selected source lists and campaign destination for duplicate contacts…",
    })
    emails_by_list = _preflight_campaign(selected_lists, target_list_id)

    outcomes: list[dict[str, Any]] = []
    total_added = 0
    total_send_requests_confirmed = 0
    stop_after_failure = False

    for index, item in enumerate(selected_lists, start=1):
        list_id = int(item["list_id"])
        segment_id = str(item["segment_id"])
        list_name = str(item.get("list_name") or list_id)
        emails = emails_by_list[list_id]

        row: dict[str, Any] = {
            "list_id": list_id,
            "list_name": list_name,
            "segment_id": segment_id,
            "status": "processing",
            "source_contacts": len(emails),
        }

        if stop_after_failure:
            row["status"] = "not_started"
            row["message"] = "Not started because the previous segment did not receive send-request confirmation."
            outcomes.append(row)
            progress({
                "index": index,
                "total": len(selected_lists),
                "message": f"Skipping {list_name}; previous segment did not complete.",
                "segment": row,
            })
            continue

        try:
            # Use the exact HTML file selected in the campaign UI. No AI
            # generation or template-registry lookup happens in this flow.
            html_path = item.get("local_html_path")
            if not html_path:
                raise BrevoCampaignError("No local HTML file was selected for this segment.")
            try:
                with open(html_path, "r", encoding="utf-8") as html_file:
                    html = html_file.read()
            except OSError as exc:
                raise BrevoCampaignError(
                    f"Could not read selected HTML file '{item.get('local_html_name', html_path)}': {exc}"
                ) from exc
            if not html.strip():
                raise BrevoCampaignError("The selected HTML file is empty.")

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": f"Uploading selected HTML file {item.get('local_html_name', '')} to shared Brevo template {brevo_template_id}…",
                "segment": row,
            })
            update_shared_template(brevo_template_id, html)
            row["template_updated"] = True

            # Capture the lower time boundary immediately before enrolling this cohort.
            segment_started_at = datetime.now(timezone.utc)
            progress({
                "index": index,
                "total": len(selected_lists),
                "message": f"Adding {len(emails)} contacts from {list_name} to the campaign trigger list…",
                "segment": row,
            })
            added, add_warnings = add_contacts_to_campaign_list(target_list_id, emails)
            row["contacts_verified_in_campaign"] = added
            row["already_present_or_add_warnings"] = add_warnings
            total_added += added

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": (
                    f"Waiting for Brevo transactional `requests` events for all "
                    f"{len(emails)} {list_name} recipients. The next segment will not "
                    "start until these are confirmed…"
                ),
                "segment": row,
            })

            confirmation = wait_for_send_requests(
                template_id=brevo_template_id,
                emails=emails,
                started_at=segment_started_at,
                progress=lambda message: progress({
                    "index": index,
                    "total": len(selected_lists),
                    "message": f"{list_name}: {message}",
                    "segment": row,
                }),
            )

            row.update({
                "status": "success",
                "send_requests_confirmed": confirmation["confirmed"],
                "selected_html_file": item.get("local_html_name"),
            })
            total_send_requests_confirmed += confirmation["confirmed"]

        except Exception as exc:
            row["status"] = "failed"
            row["error"] = str(exc)
            stop_after_failure = True

        outcomes.append(row)
        progress({
            "index": index,
            "total": len(selected_lists),
            "message": (
                f"{list_name}: {row['status']}"
                + (
                    f" — {row.get('send_requests_confirmed', 0)} send requests confirmed"
                    if row["status"] == "success"
                    else f" — {row.get('error', row.get('message', ''))}"
                )
            ),
            "segment": row,
        })

    return {
        "target_list_id": target_list_id,
        "brevo_template_id": brevo_template_id,
        "segments": outcomes,
        "total_contacts_verified": total_added,
        "total_send_requests_confirmed": total_send_requests_confirmed,
        "successful_segments": sum(1 for row in outcomes if row["status"] == "success"),
        "failed_segments": sum(1 for row in outcomes if row["status"] == "failed"),
        "not_started_segments": sum(1 for row in outcomes if row["status"] == "not_started"),
    }
