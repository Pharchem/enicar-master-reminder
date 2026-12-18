#!/usr/bin/env python3
"""Tell the director when the daily reminder job fails.

Until now a failed run told nobody. The job reports success or failure to
GitHub and nothing else, so the three-day Gmail outage in August 2026 was only
noticed later, by hand. This closes that gap.

Called by the workflow's `if: failure()` step. Reuses the engine's own config
and SMTP sender so the alert goes out the same way the reminders do.

    python3 engine/alert_failure.py            # send
    python3 engine/alert_failure.py --print    # render only, send nothing
"""
from __future__ import annotations
import argparse, importlib.util, os, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("eng", ROOT / "engine" / "reminder_engine.py")
eng = importlib.util.module_from_spec(spec); sys.modules["eng"] = eng; spec.loader.exec_module(eng)


def build(cfg: dict) -> dict:
    tz = cfg.get("timezone", "Asia/Kolkata")
    now = datetime.now(ZoneInfo(tz))
    today = now.date()

    # How far behind are we? The mark is the last IST date fully processed, so
    # it says exactly how many days of reminders are currently outstanding.
    mark = eng.read_mark(eng.mark_path(ROOT / "sent-log" / "sent_log.csv"))
    if mark is None:
        behind = "unknown (no last-processed record found)"
    else:
        n = (today - mark).days
        behind = (f"{mark.isoformat()} — nothing outstanding yet" if n <= 0 else
                  f"{mark.isoformat()} — {n} day(s) of reminders outstanding")

    repo = os.environ.get("GITHUB_REPOSITORY", "Pharchem/enicar-master-reminder")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if run_id else f"{server}/{repo}/actions"
    cap = int(cfg.get("catchup_max_days", 7))

    body = f"""The daily reminder job failed. No reminder emails went out on this run.

  When            {now.strftime('%d %b %Y, %H:%M')} IST
  Last processed  {behind}

WHAT HAPPENS NEXT

The job runs again a few times a day. Because the engine records how far it has
got, the next successful run sends the missed days automatically, oldest first,
going back up to {cap} days. So a single failure costs nothing as long as it is
fixed within {cap} days. Past that, the skipped days are reported and dropped.

IF IT KEEPS FAILING

The one failure this system has had was the Gmail app password being rejected
(SMTP 534, three days in August 2026). Check that first: the MAIL_APP_PASSWORD
secret must be a current Google app password for {cfg.get('director_email', '')}.
A password is void once that Google account's password changes, or once
two-step verification is turned off and on again.

The run log says which step failed and why:

  {run_url}

This alert is sent only when the job fails. A normal day is silent.
"""
    return {"to": [cfg.get("director_email")],
            "cc": [], "critical": True,
            "subject": f"[ACTION NEEDED] Reminder job failed - {today.strftime('%d %b %Y')}",
            "body": body}


def main() -> int:
    ap = argparse.ArgumentParser(description="Alert the director that the reminder job failed.")
    ap.add_argument("--print", dest="dry", action="store_true",
                    help="Render the alert and exit without sending.")
    args = ap.parse_args()
    cfg = eng.load_config()
    msg = build(cfg)
    if args.dry:
        print(f"TO: {', '.join(msg['to'])}\nSUBJECT: {msg['subject']}\n\n{msg['body']}")
        return 0
    try:
        eng.send_smtp(cfg, msg)
    except Exception as exc:                      # noqa: BLE001 - must never mask the real failure
        # If SMTP is itself what broke, say so here and let the workflow's
        # GitHub-issue step — which does not depend on SMTP — carry the alert.
        print(f"[ALERT FAILED] could not email the failure notice: {exc}", file=sys.stderr)
        return 1
    print(f"Failure alert sent to {', '.join(msg['to'])}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
