"""Post the next waiting reel from reels/queue.json. Runs from .github/workflows/reels.yml. Standard library only.

A reel is a folder, reels/<id>/, holding reel.mp4 (1080x1920, H.264, AAC) and caption.txt.
Each run posts at most one, oldest first: one for each time in "times" (New York, ["12:00", "17:00"]).
Two reels are always at least "hours_between" hours apart, so a late run never posts them back to back.
Every reel goes out with Instagram's AI label. If Instagram won't take the label, the reel isn't posted.

While Meta refuses the token, the run says so and stops without failing, so the reels go out by
themselves on the first run after access works again.

Environment: IG_ACCESS_TOKEN, IG_USER_ID, and DRY_RUN=1 to check everything and post nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import load_config, load_json, save_json  # noqa: E402
from publish import NOT_READY_CODE, ApiError, Instagram, connect, handle_mismatch, now_local, summary  # noqa: E402

REELS = Path(__file__).resolve().parent.parent / "reels"
STATE = REELS / "state.json"
ACCESS_CODES = {3, 10, 190, 200}   # the token or its permissions are the problem, so retrying now won't help
POLL_SECONDS = 8
POLL_TRIES = 60
RESCUE_TRIES = 8                   # about a minute, then push the file again: that wakes a stalled upload


def next_reel(queue: dict, state: dict, now: dt.datetime) -> tuple[dict | None, str]:
    """(the reel to post now, or None; why)"""
    done = state["reels"]
    waiting = [r for r in queue["reels"] if r["id"] not in done]
    if not waiting:
        return None, "Every reel in the queue is posted."
    # An extra has its own time ("extra_at") and goes out on top of the daily ones: it takes nobody's place and starts no gap.
    extras = {r["id"] for r in queue["reels"] if r.get("extra_at")}
    ready = [r for r in waiting if r.get("extra_at") and dt.datetime.fromisoformat(r["extra_at"]) <= now]
    regular, why = next_regular({**queue, "reels": [r for r in queue["reels"] if r["id"] not in extras]},
                                {k: v for k, v in done.items() if k not in extras}, now)
    if regular or not ready:
        return regular, why
    return ready[0], ""


def next_regular(queue: dict, done: dict, now: dt.datetime) -> tuple[dict | None, str]:
    """The same answer for the daily reels alone."""
    waiting = [r for r in queue["reels"] if r["id"] not in done]
    if not waiting:
        return None, "Every daily reel in the queue is posted."
    posted = [dt.datetime.fromisoformat(r["posted_at"].replace("+0000", "+00:00")).astimezone(now.tzinfo) for r in done.values()]
    times = queue.get("times")
    if times:
        due = sum(now.strftime("%H:%M") >= t for t in times)
        today = sum(p.date() == now.date() for p in posted)
        if today >= due:
            return None, f"Next reel: {waiting[0]['id']}. {today} posted today, and reels go out at {', '.join(times)}."
    if posted:
        ready = max(posted) + dt.timedelta(hours=queue.get("hours_between", 3))
        if now < ready:
            return None, f"Next reel: {waiting[0]['id']}, not before {ready:%b %d, %I:%M %p}."
    return waiting[0], ""


def already_posted(ig: Instagram, ig_id: str, caption: str) -> dict | None:
    """Guards against posting twice when a run published but couldn't save its log."""
    first = caption.splitlines()[0].strip()
    for m in ig.call("GET", f"{ig_id}/media", {"fields": "id,caption,permalink,timestamp", "limit": 15}).get("data", []):
        if ((m.get("caption") or "").strip().splitlines() or [""])[0].strip() == first:
            return m
    return None


def upload(ig: Instagram, uri: str, video: Path) -> bool:
    """Send the file straight to Instagram. False means it has the file but stopped waiting for its own processing."""
    size = video.stat().st_size
    req = urllib.request.Request(uri, data=video.read_bytes(), method="POST", headers={
        "Authorization": f"OAuth {ig.token}", "offset": "0", "file_size": str(size),
        "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            r.read()
        return True
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if "ProcessingFailedError" in body and "unauthorized" not in body:
            print("Instagram has the file and is still processing it.")
            return False
        raise ApiError(f"The video upload failed: HTTP {e.code} {body[:300]}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ApiError(f"The video upload failed: {e}") from None


def wait(ig: Instagram, container: str, tries: int) -> dict:
    info: dict = {}
    for n in range(tries):
        info = ig.call("GET", container, {"fields": "status_code,status"})
        if info.get("status_code") in ("FINISHED", "ERROR", "EXPIRED"):
            break
        if n < tries - 1:
            time.sleep(POLL_SECONDS)
    return info


def prepare(ig: Instagram, ig_id: str, reel: dict, caption: str, tries: int = 3) -> str:
    """A finished but unpublished copy on Instagram. Nothing is public yet, so starting over is safe."""
    why = ""
    for attempt in range(1, tries + 1):
        made = ig.call("POST", f"{ig_id}/media", {
            "media_type": "REELS", "upload_type": "resumable", "caption": caption, "is_ai_generated": "true",
            "thumb_offset": int(reel.get("cover_seconds", 1) * 1000)})
        uri = made.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ig.version}/{made['id']}"
        try:
            video = REELS / reel["id"] / "reel.mp4"
            clean = upload(ig, uri, video)
            info = wait(ig, made["id"], POLL_TRIES if clean else RESCUE_TRIES)
            if not clean and info.get("status_code") == "IN_PROGRESS":
                try:
                    upload(ig, uri, video)
                except ApiError as e:  # being refused here is fine
                    print(f"Second push: {e}")
                info = wait(ig, made["id"], POLL_TRIES)
            if info.get("status_code") == "FINISHED":
                return made["id"]
            why = info.get("status") or info.get("status_code") or "no answer"
        except ApiError as e:
            if e.code in ACCESS_CODES:
                raise
            why = str(e)
        print(f"Attempt {attempt}: {why}")
    raise ApiError(f"Instagram couldn't process {reel['id']}: {why}")


def publish(ig: Instagram, ig_id: str, container: str) -> str:
    for attempt in range(5):
        try:
            return ig.call("POST", f"{ig_id}/media_publish", {"creation_id": container}, retries=0)["id"]
        except ApiError as e:
            if e.code != NOT_READY_CODE or attempt == 4:
                raise
            time.sleep(10)
    raise ApiError("Instagram never became ready to publish")  # not reached


def main() -> int:
    cfg = load_config()
    if cfg.get("paused"):
        summary("Posting is paused in config.json.")
        return 0
    dry = os.environ.get("DRY_RUN", "0").lower() in ("1", "true", "yes")
    queue, state = load_json(REELS / "queue.json"), load_json(STATE)
    reel, why = next_reel(queue, state, now_local(cfg))
    if not reel:
        summary(why)
        return 0
    caption = (REELS / reel["id"] / "caption.txt").read_text(encoding="utf-8").strip()
    try:
        ig, ig_id, username = connect(cfg, os.environ.get("IG_ACCESS_TOKEN", "").strip())
    except ApiError as e:
        blocked = e.code in ACCESS_CODES or "access blocked" in str(e).lower()
        summary(f"::warning::{reel['id']} is waiting. Meta refuses this token: {e}")
        return 0 if blocked and not dry else 1
    wrong = handle_mismatch(cfg, username)
    if wrong:
        summary(f"::error::Nothing was posted. This token reaches @{username}, not @{cfg['handle']}.")
        return 1

    found = already_posted(ig, ig_id, caption)
    if found and not dry:
        media_id, when = found["id"], found.get("timestamp")
        print("This reel is already on Instagram. Repairing the log.")
    else:
        container = prepare(ig, ig_id, reel, caption)
        if dry:
            summary(f"DRY RUN: Instagram accepted {reel['id']} for @{username}. Nothing was posted.")
            return 0
        media_id, when = publish(ig, ig_id, container), None
    # log it before anything else can go wrong
    state["reels"][reel["id"]] = {"media_id": media_id, "posted_at": when or now_local(cfg).isoformat(timespec="seconds")}
    save_json(STATE, state)
    try:
        info = ig.call("GET", media_id, {"fields": "permalink"})
        state["reels"][reel["id"]]["permalink"] = info.get("permalink")
        save_json(STATE, state)
    except ApiError:
        info = {}
    summary(f"Posted {reel['id']}: {info.get('permalink') or media_id}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as e:
        print(f"::error::{e}")
        sys.exit(1)
