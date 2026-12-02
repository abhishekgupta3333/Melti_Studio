# MELTI Studio

One web app, three pages, one `.env`, one `requirements.txt`.

| Page | URL | Input | Workflow API |
|---|---|---|---|
| **Template Mailer** (was melti-mailer) | `/mailer` | fixed HTML template + saved segment + email purpose | `MAILER_*` (base URL + workflow ID, `runId`) |
| **Segment Builder** (was segment_core, Streamlit) | `/segment-builder` | respondent `.xlsx` → filters → aggregated brief + agent choice | `SEGMENT_*` (API URL + status URL, `jobId`) |
| **Campaign** | `/campaign` | Brevo source lists + saved segments + existing local HTML emails | Brevo API (`BREVO_API_KEY`, shared template ID) |

Template Mailer and Segment Builder post to their respective workflow APIs, poll until the job finishes, and show the result. Campaign preparation uses the Brevo API to update a shared template and process contacts from the selected lists.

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
web/                        index.html, mailer.html, segment-builder.html, campaign.html, css/, js/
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

The `/campaign` page lets you select multiple Brevo source lists and one destination campaign list. For every selected source list, map the corresponding saved segment and an existing HTML email from `output/<segment_id>/`. HTML files are discovered recursively by `GET /api/brevo/output-files/{segment_id}`; if a segment has no output folder or HTML files, its file list is empty. The backend processes selected lists sequentially:

1. Check the selected source lists and destination for duplicate contacts.
2. Upload the exact selected HTML file to the configured shared Brevo template (`BREVO_SHARED_TEMPLATE_ID`); campaign preparation does not generate or modify the local file.
3. Only if the template update succeeds, add that source list's contacts to the selected campaign list.
4. Confirm the contacts were added and wait for Brevo send-request events before processing the next segment.

Add these variables to `.env`:

```env
BREVO_API_KEY=your_brevo_api_key
BREVO_SHARED_TEMPLATE_ID=your_shared_brevo_template_id
```

Select existing HTML files under `output/<segment_id>/`. Configure the `MAILER_*` workflow settings only if you also need to generate those files with Template Mailer. Open `http://localhost:8000/campaign` after starting MELTI Studio.

**Shared-template behaviour:** this intentionally updates the same Brevo template once per selected segment, in sequence, and adds that segment's contacts immediately after the update succeeds, as requested. It does not create separate Brevo templates or send emails itself.

## Segment Template Update Webhook

Configure the incoming webhook to `POST /api/brevo/webhook` on the MELTI Studio server and include the shared secret in the `x-webhook-secret` header. The JSON body should include `contact_id`, `email`, `attributes.FIRSTNAME`, and `attributes.LASTNAME`; `LASTNAME` must match a saved segment name (case-insensitive), such as `Regular Drinkers`:

```json
{
  "contact_id": 12345,
  "email": "ada@example.com",
  "attributes": {
    "FIRSTNAME": "Ada",
    "LASTNAME": "Regular Drinkers"
  }
}
```

The handler uses `attributes.LASTNAME` to find the matching output folder by display name (case-insensitive), falling back to the saved segment ID folder. It selects the most recently modified `.html` file under that folder and logs only its path, then queues a job to update `BREVO_SHARED_TEMPLATE_ID` using the `BREVO_API_KEY`. Webhook and campaign jobs use one in-memory FIFO worker because they share the same template ID; each job updates the template, waits `BREVO_WEBHOOK_EVENT_DELAY_SECONDS` (default 5 seconds), and sends an `email_updated` event for the payload's `contact_id`, with `segment` and `email_version` (`A` for Regular Drinkers, `B` otherwise) event properties. It then waits for Brevo's transactional `requests` event for that contact and template before processing the next queued job. This prevents another segment from overwriting the template before Brevo accepts the send request, but means simultaneous contacts are handled sequentially. If confirmation times out, the job is marked as failed and the next queued job can proceed. In the Brevo automation, change the `email_updated` Wait Until timeout from 60 seconds to at least 5 minutes (10 minutes is safer for bursts); contacts may wait in this queue before their event is sent. The webhook response includes a `job_id` that can be checked at `/api/jobs/{job_id}`. A `requests` event confirms Brevo accepted a send request, not delivery. The confirmation timeout and polling interval use `BREVO_SEND_CONFIRM_TIMEOUT_SECONDS` (default 1800) and `BREVO_SEND_CONFIRM_POLL_SECONDS` (default 10). The queue is in memory and is lost if the server restarts, so keep the server process running while jobs are pending. Run one application process/worker so all jobs share the same FIFO queue. The server must have the generated output files available locally. Configure `BREVO_WEBHOOK_SECRET` in `.env`; see `.env.example`.

Configure the provider to call this Python route rather than the standalone legacy `webhook.ts` handler.

### Expose the local webhook with ngrok

1. Start MELTI Studio in one terminal with `python run.py` (default port `8000`).
2. In another terminal, run `ngrok http 8000`.
3. Copy the HTTPS forwarding URL printed by ngrok and configure the provider's webhook URL as `https://<your-ngrok-domain>/api/brevo/webhook`.
4. Configure the provider to send a `POST` with JSON and the header `x-webhook-secret` set to the same value as `BREVO_WEBHOOK_SECRET` in `.env`.

Keep both terminals running so queued webhook jobs can finish. The ngrok URL may change when its tunnel restarts; use a reserved domain if the provider needs a stable URL.
