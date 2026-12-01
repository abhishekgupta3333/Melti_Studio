# MELTI Studio

One web app, two pages, one `.env`, one `requirements.txt`.

| Page | URL | Input | Workflow API |
|---|---|---|---|
| **Template Mailer** (was melti-mailer) | `/mailer` | fixed HTML template + saved segment + email purpose | `MAILER_*` (base URL + workflow ID, `runId`) |
| **Segment Builder** (was segment_core, Streamlit) | `/segment-builder` | respondent `.xlsx` → filters → aggregated brief + agent choice | `SEGMENT_*` (API URL + status URL, `jobId`) |

Both pages post to the internal platform, poll until the job finishes, and show the result.
Each page keeps its own API client, so the two different endpoints never mix.

## Run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in the block(s) you use
python run.py               # http://127.0.0.1:8000
```

No credentials yet? Set `STUB_MODE=true` in `.env` to try both pages with fake content.
The header badge on each page shows Connected / Stub / Not configured, and a banner lists any missing `.env` values.

## .env

See `.env.example`. New names are `MAILER_*` and `SEGMENT_*`. The old names from the two
projects (`WORKFLOW_BASE_URL`, `X_CLIENT_ID`, `WORKFLOW_API_URL`, `WORKFLOW_CLIENT_ID`, …) still work as fallbacks,
so you can paste both old `.env` files together. The Segment Builder agent node IDs
(previously hard-coded in `app.py`) are now `SEGMENT_NODE_*`.

## Layout

```
run.py                      launcher (+ CLI: templates, segments, mail)
server/
  config.py                 single config, both APIs
  main.py                   Starlette app: pages + /api/*
  jobs.py                   shared background-job store (polled at /api/jobs/{id})
  mailer/                   Template Mailer logic (unchanged from melti-mailer)
  segment_builder/          core.py (filters/brief), workflow.py (API client), JSON schemas
web/                        index.html, mailer.html, segment-builder.html, css/, js/
templates/                  HTML templates (see templates/README.md)
segments_docs/              saved segments for the Mailer (see segments_docs/README.md)
output/                     Mailer results         email_runs/   Segment Builder run evidence
```

## Notes

- The respondent file is held in server memory only; just the aggregated brief is sent. Sensitive columns are filterable but never sent (unchanged).
- The "Send" button sends exactly the brief you reviewed (stored server-side by ID). Changing any input marks it stale until rebuilt.
- Saved run folders in `email_runs/` are identical to before (`payload.json`, `http_log.jsonl`, `email.json`, …).
- Dropped as unused leftovers: `segments/batch.json`, `template/TEMPLATE_01.html`, `people/`.

## Brevo Campaign Preparation

The `/campaign` page lets you select multiple Brevo source lists and one destination campaign list. For every selected source list, map the corresponding saved segment and local HTML template. The backend processes selected lists sequentially:

1. Generate the segment-specific HTML using the existing Template Mailer workflow.
2. Update the configured shared Brevo template (`BREVO_SHARED_TEMPLATE_ID`).
3. Only if the template update succeeds, add that source list's contacts to the selected campaign list.
4. Verify that the contacts are present in the destination list and report the result for that segment.

Add these variables to `.env`:

```env
BREVO_API_KEY=your_brevo_api_key
BREVO_SHARED_TEMPLATE_ID=your_shared_brevo_template_id
```

The existing `MAILER_*` workflow settings must also be configured because campaign preparation reuses the existing email-generation workflow. Open `http://localhost:8000/campaign` after starting MELTI Studio.

**Shared-template behaviour:** this intentionally updates the same Brevo template once per selected segment, in sequence, and adds that segment's contacts immediately after the update succeeds, as requested. It does not create separate Brevo templates or send emails itself.
