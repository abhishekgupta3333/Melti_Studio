# Templates

Each template is a folder with two files:

```
templates/<template_id>/
├── template.html     # raw HTML; placeholders are {{TOKEN_NAME}}
└── meta.json         # describes the template to the system
```

To add a new template: drop a folder matching this shape. To remove one:
delete the folder. The server re-reads the directory on every API call, no
restart needed.

## meta.json fields

| Field | Purpose |
|---|---|
| `id` | Must match the folder name. Used in URLs and output paths. |
| `name` | Shown in the UI. |
| `description` | One-liner shown under the name. |
| `ai_placeholders` | Tokens the AI fills. These are sent to the workflow. |
| `person_placeholders` | Tokens filled later (name, city…). Left as-is in the saved file unless a person dict is supplied. |
| `system_placeholders` | URLs, image refs, etc. Values come from `defaults`. |
| `placeholder_hints` | `{ TOKEN: "what goes here" }` — sent to the agent, drives copy quality. Hints are what make or break output; invest here. |
| `defaults` | Static values for the system placeholders (and anything you want pre-set). |
| `sample_values` | Used by the preview modal and by STUB_MODE. |

On load, the registry prints a warning if a token in `template.html` isn't
declared in any of the three placeholder lists (or vice versa). Keep the
three lists in sync with the file and you'll avoid the "HTML looks empty"
class of bug.
