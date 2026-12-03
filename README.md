# MELTI Studio

One web app, three pages, one `.env`, one `requirements.txt`.

| Page | URL | Input | Backend |
|---|---|---|---|
| **Template Mailer** | `/mailer` | HTML template (grouped Group → Subgroup → Template) + saved segment + email purpose | `MAILER_*` workflow (base URL + workflow ID, `runId`) |
| **Segment Builder** | `/segment-builder` | respondent `.xlsx` (now with an `email` column) → filters → aggregated brief → tone | **Azure OpenAI** (writes the segment's `info`) + **Brevo** (`/v3/contacts/import`, creates a list named after the segment) |
| **Campaign** | `/campaign` | Brevo source lists + saved segments + existing local HTML emails | Brevo API (`BREVO_API_KEY`, shared template ID) |

Template Mailer posts to its workflow API, polls until the job finishes, and shows the result in an **editable** preview (click into the text and edit it in place, then "Save changes" writes it back to the saved file). Segment Builder no longer talks to an external workflow platform at all: it builds an aggregated, anonymised brief locally, sends that brief straight to an Azure OpenAI deployment to write the segment's `info` text, saves `{name, info}` into `segments_docs/segments.json`, and bulk-imports the filtered respondents into Brevo as a new list named after the segment.

## Run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in the block(s) you use
python run.py               # http://127.0.0.1:8000
```

No credentials yet? Set `STUB_MODE=true` in `.env` to try both pages with fake content (no Azure OpenAI or Brevo calls are made).
The header badge on each page shows Connected / Stub / Not configured, and a banner lists any missing `.env` values.

## .env

See `.env.example`:

- `MAILER_*` — the Template Mailer's workflow API (base URL, workflow ID, client id/secret).
- Azure OpenAI block (`MODEL_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `api_version`, `APIVERSION`, `SERVICE_LINE`, `BRAND`, `PROJECT`, `DEPLOYMENT`, optionally `CHAT_MODEL_NAME`, `TEMPERATURE`, `MAX_OUTPUT_TOKENS`) — used only by the Segment Builder page to write each segment's `info` text.
- `BREVO_API_KEY` (+ optional `BREVO_FOLDER_ID`) — used by the Segment Builder page to create/import the per-segment Brevo list, and by the Campaign page.

## Layout

```
run.py                      launcher (+ CLI: templates, segments, mail)
server/
  config.py                 single config, all integrations
  main.py                   Starlette app: pages + /api/*
  jobs.py                   shared background-job store (polled at /api/jobs/{id})
  mailer/
    segments_registry.py    reads/writes segments_docs/segments.json (single file, keyed by id)
    templates_registry.py   reads templates/<Group>/<Subgroup>/<template_id>/
    brevo_contacts.py       Segment Builder → Brevo /v3/contacts/import
    brevo_campaign.py       Campaign page → Brevo shared-template sending flow (unrelated, unchanged)
    api_client.py, runner.py, template_filler.py   Template Mailer's own workflow + fill logic
  segment_builder/
    core.py                 schema, filters, aggregated brief, Brevo contact-row mapping
    azure_client.py          Azure OpenAI call that writes a segment's `info` text
    schema_columns.json, input_schema.json
web/                        index.html, mailer.html, segment-builder.html, campaign.html, css/, js/
templates/                  HTML templates: <Group>/<Subgroup>/<template_id>/ (see templates/README.md)
segments_docs/              segments.json — all saved segments, one file (see segments_docs/README.md)
output/                     Template Mailer's generated/edited HTML
```

## Segment Builder flow (steps 1–4 on the page)

1. **Upload** the respondent `.xlsx` (fixed column schema + `email`). Stays in server memory only.
2. **Filter** into a segment; see live size/share and a row preview.
3. **Build segment brief** — an aggregated, anonymised JSON brief (counts and top answers only; sensitive columns such as health/diet flags are filterable but never leave the server). Pick a tone (Professional / Witty / Warm / Custom).
4. **Generate segment & push to Brevo** — in one background job:
   - sends the brief to Azure OpenAI, which returns the segment's `info` paragraph;
   - saves `{name, info}` into `segments_docs/segments.json` under a slug of the segment name — it immediately appears as a segment on the Template Mailer page;
   - re-applies the same filters to the uploaded sheet and maps each row to `first_name = respondent_id`, `last_name = segment name`, `email = email`; then calls Brevo's `POST /v3/contacts/import` with `newList.listName` set to the segment name, creating/filling that Brevo list in one call.

## Template Mailer: editing a generated email

After "Generate email" finishes, the preview is a live, click-to-edit document (native browser `designMode`, not a separate text box) — click "Edit text", change any copy directly in the rendered preview, then "Save changes" to overwrite the saved HTML file on the server (`POST /api/mailer/save`). "Download HTML" and "Open in new tab" always reflect your latest edits.

## Brevo Campaign Preparation

The `/campaign` page lets you select multiple Brevo source lists and one destination campaign list. For every selected source list, map the corresponding saved segment and an existing HTML email from `output/<segment_id>/`. HTML files are discovered recursively by `GET /api/brevo/output-files/{segment_id}`; if a segment has no output folder or HTML files, its file list is empty. The backend processes selected lists sequentially:

1. Check the selected source lists and destination for duplicate contacts.
2. Upload the exact selected HTML file to the configured shared Brevo template (`BREVO_SHARED_TEMPLATE_ID`); campaign preparation does not generate or modify the local file.
3. Only if the template update succeeds, copy that source list's contacts to the selected campaign list. Contacts remain in their source lists.
4. Confirm the contacts were added and wait for Brevo send-request events before processing the next segment.

Add these variables to `.env`:

```env
BREVO_API_KEY=your_brevo_api_key
BREVO_SHARED_TEMPLATE_ID=your_shared_brevo_template_id
```

**Shared-template behaviour:** this intentionally updates the same Brevo template once per selected segment, in sequence, and adds that segment's contacts immediately after the update succeeds. It does not create separate Brevo templates or send emails itself. (This flow is unrelated to the Segment Builder's own Brevo contacts import above — the Campaign page is for *sending*, the Segment Builder is for *building the list*.)
