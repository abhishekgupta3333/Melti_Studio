"""
Segment Builder → Brevo: bulk-import the filtered respondent list as a new
Brevo list named after the segment.

Flow: an Excel/CSV respondent file with (among its fixed columns) `email` is
filtered into a segment -> rows are mapped to first_name/last_name/email ->
POST /v3/contacts/import creates the Brevo list (named after the segment) and
imports every contact into it in one call.

Mapping (see core.build_contact_rows):
  first_name -> Brevo FIRSTNAME  (the respondent_id)
  last_name  -> Brevo LASTNAME   (the segment name, same for every row)
  email      -> the contact's email address

This is intentionally separate from mailer/brevo_campaign.py, which drives
the (unrelated) Campaign page's shared-template sending flow.
"""
from __future__ import annotations

import os
from typing import Any

import requests

BASE_URL = "https://api.brevo.com/v3"
IMPORT_TIMEOUT_SECONDS = 60


class BrevoContactsError(RuntimeError):
    pass


def _api_key() -> str:
    key = os.getenv("BREVO_API_KEY", "").strip()
    if not key:
        raise BrevoContactsError("BREVO_API_KEY is missing from .env")
    return key


def _headers() -> dict[str, str]:
    return {
        "api-key": _api_key(),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _folder_id() -> int | None:
    raw = os.getenv("BREVO_FOLDER_ID", "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def contacts_from_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    contacts = []
    for row in rows:
        email = str(row.get("email") or "").strip()
        if not email:
            continue
        contacts.append({
            "email": email,
            "attributes": {
                "FIRSTNAME": str(row.get("first_name") or ""),
                "LASTNAME": str(row.get("last_name") or ""),
            },
        })
    return contacts


def import_contacts(rows: list[dict[str, str]], segment_name: str,
                     folder_id: int | None = None) -> dict[str, Any]:
    """POST /v3/contacts/import: creates `newList` (named after the segment)
    and imports every contact into it. Returns {process_id, contacts_submitted,
    list_name, status_code}. Raises BrevoContactsError on failure."""
    contacts = contacts_from_rows(rows)
    if not contacts:
        raise BrevoContactsError("No contacts with an email address were found in this segment.")

    new_list: dict[str, Any] = {"listName": segment_name}
    resolved_folder = folder_id if folder_id is not None else _folder_id()
    if resolved_folder is not None:
        new_list["folderId"] = resolved_folder

    payload = {
        "jsonBody": contacts,
        "newList": new_list,
        "updateExistingContacts": True,
    }

    try:
        response = requests.post(
            f"{BASE_URL}/contacts/import", headers=_headers(), json=payload,
            timeout=IMPORT_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise BrevoContactsError(f"Brevo connection failed: {exc}") from exc

    if response.status_code not in (200, 201, 202):
        try:
            detail = response.json()
        except ValueError:
            detail = response.text
        raise BrevoContactsError(f"Brevo import failed ({response.status_code}): {detail}")

    body = response.json() if response.content else {}
    return {
        "process_id": body.get("processId"),
        "contacts_submitted": len(contacts),
        "list_name": segment_name,
        "status_code": response.status_code,
    }
