#!/usr/bin/env python3
"""Tests for the catch-up high-water mark.

Hermetic: synthetic rows, temp directories, SMTP and the Sheet fetch stubbed.
Nothing here can touch production state or send mail.

    python3 engine/test_catchup.py
"""
from __future__ import annotations
import csv, importlib.util, shutil, sys, tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("eng", ROOT / "engine" / "reminder_engine.py")
e = importlib.util.module_from_spec(spec); sys.modules["eng"] = e; spec.loader.exec_module(e)

TODAY = date(2026, 12, 18)
COLS = ["task_id", "department", "planner_type", "task_name", "equipment_or_item_id",
        "activity_type", "frequency", "due_type", "due_date", "report_due_date",
        "last_done_date", "action_done_date", "action_status", "report_done_date",
        "report_status", "responsible_email", "report_link", "rescheduled_from",
        "reschedule_reason", "remarks", "source_file", "decommissioned"]


def row(tid: str, due: str) -> dict:
    """One overdue pending action. nag_interval_days is 3, so a task escalates on
    the days where (today - due_date) is a positive multiple of 3 — the two rows
    below are offset by one day so one fires on 17 Dec and the other on 18 Dec."""
    r = dict.fromkeys(COLS, "")
    r.update(task_id=tid, department="Engineering", planner_type="PM",
             task_name=f"Test task {tid}", activity_type="PM", frequency="Monthly",
             due_type="on_date", due_date=due, report_due_date=due,
             action_status="pending", report_status="pending")
    return r


ROWS = [row("TEST-A-1", "2026-11-17"),   # escalates on 17 Dec (delta 30)
        row("TEST-B-1", "2026-11-18")]   # escalates on 18 Dec (delta 30)

sent: list[str] = []
e.send_smtp = lambda cfg, msg: sent.append(msg["subject"])
e.load_rows = lambda cfg, dry_run: ROWS
e.today_ist = lambda tz: TODAY

_ok = _fail = 0


def check(name: str, cond: bool, detail="") -> None:
    global _ok, _fail
    if cond:
        _ok += 1; print(f"  PASS  {name}")
    else:
        _fail += 1; print(f"  FAIL  {name}  {detail}")


def fresh(tmp: Path, mark: date | None = None) -> Path:
    shutil.rmtree(tmp / "sl", ignore_errors=True)
    (tmp / "sl").mkdir(parents=True)
    sl = tmp / "sl" / "sent_log.csv"
    sl.write_text(",".join(e.SENTLOG_HEADER) + "\n")
    if mark:
        (tmp / "sl" / e.MARK_NAME).write_text(mark.isoformat() + "\n")
    return sl


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="enicar-catchup-"))
    mark_file = tmp / "sl" / e.MARK_NAME
    try:
        print("=== 1. pending_dates() ===")
        check("no mark -> today only", e.pending_dates(None, TODAY, 7) == ([TODAY], 0))
        check("mark == today -> today only", e.pending_dates(TODAY, TODAY, 7) == ([TODAY], 0))
        check("mark ahead of today -> today only",
              e.pending_dates(date(2026, 12, 20), TODAY, 7) == ([TODAY], 0))
        check("one-day gap -> two dates",
              e.pending_dates(date(2026, 12, 16), TODAY, 7) == ([date(2026, 12, 17), TODAY], 0))
        check("three-day gap, oldest first",
              e.pending_dates(date(2026, 12, 15), TODAY, 7)
              == ([date(2026, 12, 16), date(2026, 12, 17), TODAY], 0))
        days, dropped = e.pending_dates(date(2026, 10, 1), TODAY, 7)
        check("cap keeps the newest 7 and reports the rest",
              len(days) == 7 and dropped == 71, f"{len(days)=} {dropped=}")
        check("capped window runs contiguously up to today",
              days == [date(2026, 12, 12 + i) for i in range(7)])

        print("\n=== 2. catch-up over a missed day (live path, SMTP stubbed) ===")
        sl = fresh(tmp, date(2026, 12, 16)); sent.clear()
        out = e.run_daily(dry_run=False, sentlog_path=sl, quiet=True)
        check("both owed dates processed, oldest first",
              [s["date"] for s in out] == ["2026-12-17", "2026-12-18"], [s["date"] for s in out])
        check("mark advanced to today", e.read_mark(mark_file) == TODAY)
        check("the backdated digest is labelled late", any("[17 Dec]" in s for s in sent), sent)
        check("today's digest is not labelled", not any("[18 Dec]" in s for s in sent), sent)
        check("sent-log records both send_dates",
              {r["send_date"] for r in csv.DictReader(open(sl))} == {"2026-12-17", "2026-12-18"})

        print("\n=== 3. idempotency ===")
        sent.clear()
        out = e.run_daily(dry_run=False, sentlog_path=sl, quiet=True)
        check("re-run processes today only", [s["date"] for s in out] == ["2026-12-18"])
        check("re-run sends nothing", sum(s["messages"] for s in out) == 0 and not sent)

        print("\n=== 4. a dry run delivers nothing, so it must not advance the mark ===")
        sl = fresh(tmp, date(2026, 12, 16)); sent.clear()
        e.run_daily(dry_run=True, sentlog_path=sl, quiet=True)
        check("mark untouched", e.read_mark(mark_file) == date(2026, 12, 16))
        check("no mail sent", not sent)

        print("\n=== 5. an explicit --as-of is a replay, not progress ===")
        sl = fresh(tmp, date(2026, 12, 16))
        e.run(as_of=date(2026, 12, 10), dry_run=True, sentlog_path=sl, quiet=True)
        check("mark untouched", e.read_mark(mark_file) == date(2026, 12, 16))

        print("\n=== 6. a first run never replays history ===")
        sl = fresh(tmp, None); sent.clear()
        out = e.run_daily(dry_run=False, sentlog_path=sl, quiet=True)
        check("today only", [s["date"] for s in out] == ["2026-12-18"])
        check("mark created", e.read_mark(mark_file) == TODAY)

        print("\n=== 7. the mark follows the sent-log, never production ===")
        check("path derives from the sent-log",
              e.mark_path(Path("/x/y/sent_log.csv")) == Path("/x/y/" + e.MARK_NAME))

        print(f"\n{'=' * 52}\n  {_ok} passed, {_fail} failed")
        return 1 if _fail else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
