# Segments

All segments live in **one file**: `segments.json`, keyed by segment id:

```json
{
  "health_watchers": {
    "name": "Health Watchers",
    "info": "Free text: who they are, traits, tone, dos and don'ts."
  },
  "homebodies_price_conscious": {
    "name": "Homebodies / Price-Conscious",
    "info": "..."
  }
}
```

The dict key **is** the id — there is no separate `"id"` field inside each
entry, so the id and the name are never stored twice.

The `info` string is what the Template Mailer page sends to the AI when it
writes an email for that segment, so it should read the way you want the
copywriter to read it — short, specific, actionable.

This file is read by the Template Mailer page (to list segments) and written
by the Segment Builder page: when you build a segment there, it calls Azure
OpenAI to turn the aggregated respondent brief into an `info` paragraph, then
saves `{name, info}` into this file under a slug of the segment name. No
restart needed — both pages re-read the file on every request.
