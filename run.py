"""MELTI Studio launcher.

  python run.py                 start the web app (both pages)
  python run.py templates       list Template Mailer templates
  python run.py segments        list saved segments
  python run.py mail -t classic_story -s health_watchers -p "Announce the new flavour" [-i "extra"]
                                one-shot Template Mailer generation, no browser
"""
from __future__ import annotations

import argparse

from server.config import load_config


def _serve(_a) -> int:
    import uvicorn

    cfg = load_config()
    print(f"→ MELTI Studio at http://{cfg.server_host}:{cfg.server_port}")
    for label, c in (("Template Mailer", cfg.mailer), ("Segment Builder", cfg.segments)):
        if c.stub_mode:
            print(f"  {label}: STUB MODE (real API will not be called)")
        elif c.missing():
            print(f"  {label}: not configured, missing {', '.join(c.missing())}")
        else:
            print(f"  {label}: ready")
    uvicorn.run("server.main:app", host=cfg.server_host, port=cfg.server_port, log_level="info")
    return 0


def _templates(_a) -> int:
    from server.mailer.templates_registry import TemplateRegistry

    for t in TemplateRegistry(load_config().mailer.templates_dir).list():
        print(f"- {t.id}: {t.name} ({len(t.ai_placeholders)} AI slots)")
    return 0


def _segments(_a) -> int:
    from server.mailer.segments_registry import SegmentRegistry

    for s in SegmentRegistry(load_config().mailer.segments_dir).list():
        print(f"- {s.id}: {s.name}")
    return 0


def _mail(a) -> int:
    from server.mailer.runner import generate
    from server.mailer.segments_registry import SegmentRegistry
    from server.mailer.templates_registry import TemplateRegistry

    m = load_config().mailer
    missing = m.missing()
    if missing:
        raise SystemExit(f"Template Mailer is not configured. Missing in .env: {', '.join(missing)}")
    tpl = TemplateRegistry(m.templates_dir).get(a.template)
    seg = SegmentRegistry(m.segments_dir).get(a.segment)
    print(f"▶ {seg.name} × {tpl.name}\n  Purpose: {a.purpose}")

    def tick(attempt, elapsed, completed, success):
        print(f"  [poll #{attempt:>3}] t+{elapsed:>4}s  {'done' if completed else 'running'}")

    r = generate(m, tpl, seg, a.purpose, a.instructions or "", on_tick=tick)
    print(f"  ✓ Saved: {r['saved_to']}")
    if r["unfilled_tokens"]:
        print(f"  ! Unfilled tokens left in HTML: {r['unfilled_tokens']}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="melti-studio")
    sub = p.add_subparsers(dest="cmd")
    p.set_defaults(func=_serve)
    sub.add_parser("serve", help="start the web app").set_defaults(func=_serve)
    sub.add_parser("templates").set_defaults(func=_templates)
    sub.add_parser("segments").set_defaults(func=_segments)
    q = sub.add_parser("mail")
    q.add_argument("--template", "-t", required=True)
    q.add_argument("--segment", "-s", required=True)
    q.add_argument("--purpose", "-p", required=True)
    q.add_argument("--instructions", "-i", default="")
    q.set_defaults(func=_mail)
    a = p.parse_args()
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
