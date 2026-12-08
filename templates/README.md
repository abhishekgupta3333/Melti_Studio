# Templates

Templates live **three folders deep**:

```
templates/<Group>/<Subgroup>/<template_id>/
├── template.html     # raw HTML; placeholders are {{TOKEN_NAME}}
└── meta.json         # describes the template to the system
```

- **Group** (A) — the major heading shown on the Template Mailer page, e.g. `Lifestyle Emails`.
- **Subgroup** (B) — the sub heading under it, e.g. `Narrative Stories`.
- **template_id** (C) — the template itself, e.g. `classic_story`.

Example included in this repo:

```
templates/Lifestyle Emails/Narrative Stories/classic_story/
```

To add a new template: drop a folder matching this three-level shape (reuse
an existing Group/Subgroup folder name to have it appear under the same
headings, or make up new ones — the UI reads the folder names directly). To
remove one: delete the folder. The server re-reads the whole tree on every
API call, no restart needed.

## meta.json fields

| Field | Purpose |
|---|---|
| `id` | Must match the folder name. Used in URLs and output paths. |
| `name` | Shown in the UI. |
| `description` | One-liner shown under the name. |
| `group` / `subgroup` | Optional override of the major/sub heading. If omitted, the two parent folder names are used — this is the normal case. |
| `ai_placeholders` | Tokens the AI fills. These are sent to the workflow. |
| `person_placeholders` | Tokens filled later (name, city…). Left as-is in the saved file unless a person dict is supplied. |
| `system_placeholders` | URLs, image refs, etc. Values come from `defaults`. |
| `placeholder_hints` | `{ TOKEN: "what goes here" }` — sent to the agent, drives copy quality. Hints are what make or break output; invest here. |
| `defaults` | Static values for the system placeholders (and anything you want pre-set). |
| `sample_values` | Used by the preview modal and by STUB_MODE. |

`FIRST_NAME` is an internal person placeholder. Before a template is uploaded,
the campaign sender converts it to Brevo's `contact.FIRSTNAME` attribute and
uses "there" when that attribute is empty. Do not write template-engine
conditionals such as Jinja `{% if %}` around this placeholder.

On load, the registry prints a warning if a token in `template.html` isn't
declared in any of the three placeholder lists (or vice versa). Keep the
three lists in sync with the file and you'll avoid the "HTML looks empty"
class of bug.
