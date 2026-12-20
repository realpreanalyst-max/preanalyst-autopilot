"""Re-date every post that hasn't gone out yet.

  python scripts/reschedule.py --start 2027-01-02            # one a day from Jan 2
  python scripts/reschedule.py --start 2027-01-02 --every 2  # every other day
  python scripts/reschedule.py --start 2027-01-02 --skip-weekends

Posted and skipped posts keep their dates. Posts with an "expires" date keep it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import POSTS_FILE, load_state, save_json  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="YYYY-MM-DD")
    ap.add_argument("--every", type=int, default=1, help="days between posts")
    ap.add_argument("--skip-weekends", action="store_true")
    args = ap.parse_args()

    data = json.loads(POSTS_FILE.read_text(encoding="utf-8"))
    done = {k for k, v in load_state()["posts"].items() if v.get("status") in ("posted", "skipped")}
    day = dt.date.fromisoformat(args.start)
    moved = 0
    for post in sorted(data["posts"], key=lambda p: (p["date"], p["id"])):
        if post["id"] in done:
            continue
        while args.skip_weekends and day.weekday() >= 5:
            day += dt.timedelta(days=1)
        post["date"] = day.isoformat()
        moved += 1
        day += dt.timedelta(days=args.every)
    save_json(POSTS_FILE, data)
    print(f"Re-dated {moved} queued posts starting {args.start}.")


if __name__ == "__main__":
    main()
