
"""Brevo campaign manager.

For each selected source list:
1. Read the selected generated HTML from output/.
2. Update the shared Brevo template.
3. Retrieve contacts from the source list.
4. Add contacts to the campaign destination list.
5. Verify destination membership.
6. Remove verified contacts from the source list.
7. Verify source-list removal.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

import requests


BASE_URL = "https://api.brevo.com/v3"
BATCH_SIZE = 150


class BrevoCampaignError(RuntimeError):
    pass


# ============================================================
# BREVO API HELPERS
# ============================================================

def _headers() -> dict[str, str]:
    api_key = os.getenv("BREVO_API_KEY", "").strip()

    if not api_key:
        raise BrevoCampaignError(
            "BREVO_API_KEY is missing from .env"
        )

    return {
        "api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _request(
    method: str,
    path: str,
    **kwargs: Any,
) -> Any:

    try:
        response = requests.request(
            method,
            f"{BASE_URL}{path}",
            headers=_headers(),
            timeout=60,
            **kwargs,
        )

    except requests.RequestException as exc:
        raise BrevoCampaignError(
            f"Brevo connection failed: {exc}"
        ) from exc

    if response.status_code >= 400:

        try:
            detail = response.json()
        except ValueError:
            detail = response.text

        raise BrevoCampaignError(
            f"Brevo API {response.status_code}: {detail}"
        )

    if response.status_code == 204 or not response.content:
        return {}

    return response.json()


# ============================================================
# BREVO LISTS
# ============================================================

def get_list_contacts(
    list_id: int,
) -> list[dict[str, Any]]:
    """Retrieve all contacts belonging to a Brevo list."""

    contacts: list[dict[str, Any]] = []

    offset = 0
    limit = 500

    while True:

        body = _request(
            "GET",
            f"/contacts/lists/{list_id}/contacts",
            params={
                "limit": limit,
                "offset": offset,
            },
        )

        page = body.get("contacts", [])

        contacts.extend(page)

        if len(page) < limit:
            break

        offset += limit

    return contacts


def list_brevo_lists() -> list[dict[str, Any]]:
    """Fetch Brevo lists with actual contact counts."""

    result: list[dict[str, Any]] = []

    offset = 0
    limit = 50

    while True:

        body = _request(
            "GET",
            "/contacts/lists",
            params={
                "limit": limit,
                "offset": offset,
            },
        )

        page = body.get("lists", [])

        for item in page:

            list_id = int(item["id"])

            contacts = get_list_contacts(list_id)

            result.append({
                **item,
                "id": list_id,
                "totalSubscribers": len(contacts),
            })

        if len(page) < limit:
            break

        offset += limit

    return result


# ============================================================
# GENERATED EMAIL FILES
# ============================================================

def list_generated_emails(
    output_dir: Path,
    segment_id: str,
) -> list[dict[str, str]]:
    """
    Find generated HTML files under:

    output/<segment_id>/**.html

    Returns paths relative to output/.
    """

    root = Path(output_dir).resolve()
    segment_dir = (root / segment_id).resolve()

    if not segment_dir.is_relative_to(root):
        raise BrevoCampaignError(
            "Invalid segment directory."
        )

    if not segment_dir.exists() or not segment_dir.is_dir():
        return []

    files = []

    for path in sorted(segment_dir.rglob("*.html")):

        resolved = path.resolve()

        if not resolved.is_relative_to(root):
            continue

        files.append({
            "path": resolved.relative_to(root).as_posix(),
            "name": path.name,
            "template_folder": path.parent.name,
        })

    return files


def read_generated_email(
    output_dir: Path,
    relative_path: str,
) -> str:
    """Safely read a selected generated HTML file."""

    root = Path(output_dir).resolve()
    html_path = (root / relative_path).resolve()

    if not html_path.is_relative_to(root):
        raise BrevoCampaignError(
            "Invalid generated email path."
        )

    if (
        not html_path.is_file()
        or html_path.suffix.lower() != ".html"
    ):
        raise BrevoCampaignError(
            "Selected generated HTML file does not exist."
        )

    html = html_path.read_text(encoding="utf-8")

    if not html.strip():
        raise BrevoCampaignError(
            "Selected HTML file is empty."
        )

    return html


# ============================================================
# UPDATE SHARED BREVO TEMPLATE
# ============================================================

def update_shared_template(
    template_id: int,
    html: str,
) -> None:
    """Update the shared Brevo SMTP template."""

    if not html.strip():
        raise BrevoCampaignError(
            "Cannot update Brevo template with empty HTML."
        )

    _request(
        "PUT",
        f"/smtp/templates/{template_id}",
        json={
            "htmlContent": html,
        },
    )


# ============================================================
# CONTACT EMAIL HELPERS
# ============================================================

def _normalise_emails(
    emails: list[str],
) -> list[str]:

    return sorted({
        email.strip().lower()
        for email in emails
        if email and email.strip()
    })


def _emails_in_list(
    list_id: int,
) -> set[str]:

    contacts = get_list_contacts(list_id)

    return {
        contact["email"].strip().lower()
        for contact in contacts
        if contact.get("email")
    }


# ============================================================
# MOVE CONTACTS BETWEEN LISTS
# ============================================================

def move_contacts_to_campaign_list(
    source_list_id: int,
    target_list_id: int,
    emails: list[str],
) -> dict[str, Any]:
    """
    Move contacts from a source list to a campaign list.

    Important:
    A contact is removed from its source list only after
    its membership in the destination list is verified.
    """

    if source_list_id == target_list_id:
        raise BrevoCampaignError(
            "Source and destination lists cannot be the same."
        )

    emails = _normalise_emails(emails)

    if not emails:
        return {
            "source_contacts": 0,
            "verified_in_target": 0,
            "removed_from_source": 0,
            "removal_failed": 0,
            "not_verified_in_target": 0,
        }

    # --------------------------------------------------------
    # STEP 1: ADD CONTACTS TO TARGET LIST
    # --------------------------------------------------------

    add_errors = []

    for start in range(0, len(emails), BATCH_SIZE):

        batch = emails[start:start + BATCH_SIZE]

        try:
            _request(
                "POST",
                f"/contacts/lists/{target_list_id}/contacts/add",
                json={
                    "emails": batch,
                },
            )

        except BrevoCampaignError as exc:
            # A 400 can occur if some contacts already belong
            # to the destination. Verify actual membership next.
            add_errors.append(str(exc))

    # --------------------------------------------------------
    # STEP 2: VERIFY TARGET MEMBERSHIP
    # --------------------------------------------------------

    target_emails = _emails_in_list(target_list_id)

    verified = [
        email
        for email in emails
        if email in target_emails
    ]

    not_verified = [
        email
        for email in emails
        if email not in target_emails
    ]

    # Never remove contacts that are not verified in target.
    if not verified:
        return {
            "source_contacts": len(emails),
            "verified_in_target": 0,
            "removed_from_source": 0,
            "removal_failed": 0,
            "not_verified_in_target": len(not_verified),
            "add_errors": add_errors,
        }

    # --------------------------------------------------------
    # STEP 3: REMOVE VERIFIED CONTACTS FROM SOURCE
    # --------------------------------------------------------

    removal_errors = []

    for start in range(0, len(verified), BATCH_SIZE):

        batch = verified[start:start + BATCH_SIZE]

        try:
            _request(
                "POST",
                f"/contacts/lists/{source_list_id}/contacts/remove",
                json={
                    "emails": batch,
                },
            )

        except BrevoCampaignError as exc:
            removal_errors.append(str(exc))

    # --------------------------------------------------------
    # STEP 4: VERIFY SOURCE REMOVAL
    # --------------------------------------------------------

    remaining_source_emails = _emails_in_list(
        source_list_id
    )

    removed = [
        email
        for email in verified
        if email not in remaining_source_emails
    ]

    removal_failed = [
        email
        for email in verified
        if email in remaining_source_emails
    ]

    return {
        "source_contacts": len(emails),
        "verified_in_target": len(verified),
        "removed_from_source": len(removed),
        "removal_failed": len(removal_failed),
        "not_verified_in_target": len(not_verified),
        "add_errors": add_errors,
        "removal_errors": removal_errors,
    }


# ============================================================
# CAMPAIGN PROCESSING
# ============================================================

def run_campaign(
    *,
    selected_lists: list[dict[str, Any]],
    target_list_id: int,
    brevo_template_id: int,
    output_dir: Path,
    progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """
    Process selected source lists sequentially.

    For every list:

    1. Read selected generated HTML.
    2. Update shared Brevo template.
    3. Retrieve source contacts.
    4. Add contacts to campaign destination.
    5. Verify destination membership.
    6. Remove verified contacts from source.
    7. Verify source removal.
    """

    outcomes: list[dict[str, Any]] = []

    total_verified = 0
    total_removed = 0
    total_removal_failed = 0

    for index, item in enumerate(
        selected_lists,
        start=1,
    ):

        list_id = int(item["list_id"])

        list_name = str(
            item.get("list_name") or list_id
        )

        segment_id = str(item["segment_id"])

        output_file = str(item["output_file"])

        row: dict[str, Any] = {
            "list_id": list_id,
            "list_name": list_name,
            "segment_id": segment_id,
            "output_file": output_file,
            "status": "processing",
        }

        try:

            # ------------------------------------------------
            # STEP 1: READ GENERATED HTML
            # ------------------------------------------------

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": (
                    f"Reading generated email for {list_name}…"
                ),
                "segment": row,
            })

            html = read_generated_email(
                output_dir,
                output_file,
            )

            # ------------------------------------------------
            # STEP 2: UPDATE SHARED TEMPLATE
            # ------------------------------------------------

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": (
                    f"Updating shared Brevo template "
                    f"for {list_name}…"
                ),
                "segment": row,
            })

            update_shared_template(
                brevo_template_id,
                html,
            )

            row["template_updated"] = True

            # ------------------------------------------------
            # STEP 3: RETRIEVE SOURCE CONTACTS
            # ------------------------------------------------

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": (
                    f"Retrieving contacts from {list_name}…"
                ),
                "segment": row,
            })

            contacts = get_list_contacts(list_id)

            emails = _normalise_emails([
                contact["email"]
                for contact in contacts
                if contact.get("email")
            ])

            # ------------------------------------------------
            # STEP 4: MOVE CONTACTS
            # ------------------------------------------------

            progress({
                "index": index,
                "total": len(selected_lists),
                "message": (
                    f"Moving {len(emails)} contacts from "
                    f"{list_name} to campaign list…"
                ),
                "segment": row,
            })

            move_result = move_contacts_to_campaign_list(
                source_list_id=list_id,
                target_list_id=target_list_id,
                emails=emails,
            )

            total_verified += move_result[
                "verified_in_target"
            ]

            total_removed += move_result[
                "removed_from_source"
            ]

            total_removal_failed += move_result[
                "removal_failed"
            ]

            # ------------------------------------------------
            # STEP 5: RECORD RESULT
            # ------------------------------------------------

            if move_result["not_verified_in_target"] > 0:
                status = "partial"

            elif move_result["removal_failed"] > 0:
                status = "partial"

            else:
                status = "success"

            row.update({
                "status": status,
                **move_result,
            })

        except Exception as exc:

            row["status"] = "failed"
            row["error"] = str(exc)

        outcomes.append(row)

        progress({
            "index": index,
            "total": len(selected_lists),
            "message": (
                f"{list_name}: {row['status']}"
            ),
            "segment": row,
        })

    # ========================================================
    # FINAL CAMPAIGN SUMMARY
    # ========================================================

    successful = sum(
        1 for item in outcomes
        if item["status"] == "success"
    )

    partial = sum(
        1 for item in outcomes
        if item["status"] == "partial"
    )

    failed = sum(
        1 for item in outcomes
        if item["status"] == "failed"
    )

    return {
        "target_list_id": target_list_id,
        "brevo_template_id": brevo_template_id,
        "segments": outcomes,
        "total_contacts_verified": total_verified,
        "total_contacts_removed_from_sources": total_removed,
        "total_removal_failures": total_removal_failed,
        "successful_segments": successful,
        "partial_segments": partial,
        "failed_segments": failed,
    }
