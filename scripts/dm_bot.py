"""Answer keyword comments with a private DM: comment TIMELINE or PLAYBOOK, get the Gumroad link.

Runs every hour from .github/workflows/dm.yml. Standard library only: no AI, no server, no monthly bill.

How it works
  - Reads the comments on the account's recent posts. Instagram allows one private reply per comment,
    sent within 7 days of the comment, so anything older than "lookback_days" is left alone.
  - A comment containing a keyword from config.json "dm.links" (TIMELINE, PLAYBOOK) gets that keyword's
    message from "dm.messages" as a private reply, and one of "dm.public_reply" as a short reply under it.
  - One DM per person per post: a second keyword comment from the same person on the same post is skipped.
  - Every comment it handles is logged in content/dm_state.json by comment id, with the person stored only
    as a one-way hash. No usernames or message text are stored: the repo is public.

Environment
  IG_ACCESS_TOKEN  the same token the publisher uses (GitHub secret)
  IG_USER_ID       optional, as for the publisher
  DRY_RUN=1        show who would get which DM, send nothing, change nothing

The token needs two permissions besides posting: instagram_manage_comments and instagram_manage_messages.
In the Instagram app, Settings > Messages and story replies > Message controls > Connected tools >
Allow access to messages must be on.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import ROOT, load_config, load_json, save_json  # noqa: E402
from publish import ApiError, connect, summary  # noqa: E402

DM_STATE_FILE = ROOT / "content" / "dm_state.json"
MEDIA_LIMIT = 50          # recent posts to look through
MEDIA_MAX_AGE_DAYS = 60   # a 7-day-old comment can sit on an older post, so look back further for posts
COMMENT_PAGES = 10        # up to 500 comments per post per run
KEEP_LOG_DAYS = 30        # log entries older than this are pruned
# Errors that mean the token or app setup is wrong: stop and leave the comments for the next run.
SETUP_CODES = {3, 10, 190, 200, 230}

PERMISSION_HELP = ("The token can't read comments or send DMs. In the Meta app dashboard, add "
                   "instagram_manage_comments and instagram_manage_messages to the token's configuration, "
                   "generate a new token and paste it into the IG_ACCESS_TOKEN secret. Also check the "
                   "Instagram app: Settings > Messages and story replies > Message controls > Connected tools > "
                   "Allow access to messages.")


def now_utc() -> dt.datetime:
    forced = os.environ.get("FORCE_NOW")
    if forced:
        return dt.datetime.fromisoformat(forced).astimezone(dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def parse_ts(value: str | None) -> dt.datetime | None:
    """Instagram timestamps look like 2026-12-21T19:23:45+0000."""
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return dt.datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


TOPICS = {"GPA", "WEAKNESS", "EMAIL", "QUESTIONS", "SUPERDAY", "TECHNICALS"}   # everyday words, so they only count when the comment is the request
POLITE = set("A AN THE PLEASE PLS PLZ SEND SENT ME DM I WANT NEED CAN COULD GET HAVE YOU TO FOR CARD CARDS HI HEY THANKS THANK THX TY".split())


def find_keyword(text: str | None, keywords: list[str]) -> str | None:
    """The keyword that appears first in the comment, as a word of its own, in any case.

    "TIMELINE", "timeline!!", "Timeline please" and "TIMELINE 🙏" match; "mytimeline" doesn't.
    In a comment of up to three words, one typo or a split word ("timline", "play book") counts too.
    The TOPICS are words people also just use, so they count only when nothing else is said.
    """
    if not text:
        return None
    upper = text.upper()
    topics = [k for k in keywords if k in TOPICS]
    keywords = [k for k in keywords if k not in TOPICS]
    best: tuple[int, str] | None = None
    for kw in keywords:
        m = re.search(rf"(?<![A-Z0-9]){re.escape(kw.upper())}(?![A-Z0-9])", upper)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), kw)
    if best:
        return best[1]
    words = re.findall(r"[A-Z0-9]+", upper)
    if 0 < len(words) <= 3:  # a short comment with a typo ("timline", "play book", "timelines pls") is still a request
        for w in [*words, *("".join(p) for p in zip(words, words[1:]))]:
            for kw in keywords:
                if _one_slip(w, kw.upper()):
                    return kw
    asked = [w for w in re.findall(r"[A-Z0-9]+", upper) if w not in POLITE]
    if len(asked) == 1:  # "GPA", "gpa please", "can you send me the email"; not "my gpa is a 3.1"
        for kw in topics:
            if asked[0] == kw.upper() or (len(kw) > 4 and _one_slip(asked[0], kw.upper())):
                return kw
    return None


def _one_slip(a: str, b: str) -> bool:
    """The same word, give or take one letter added, dropped, changed or swapped with its neighbor."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i + 1:] == b[i:] or a[i:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


def message_for(keyword: str, dm: dict) -> str:
    links = dm.get("links", {})
    template = dm.get("messages", {}).get(keyword) or "Here's the link: {" + keyword + "}"
    return template.format_map(links)


def person_key(media_id: str, username: str | None) -> str | None:
    """A one-way stand-in for "this person on this post", so the public log holds no usernames."""
    if not username:
        return None
    return hashlib.sha256(f"{media_id}:{username.lower()}".encode()).hexdigest()[:16]


def pick_public_reply(replies, comment_id: str) -> str:
    """dm.public_reply may be one line or a list to rotate through (chosen by comment, so reruns agree)."""
    if isinstance(replies, str):
        return replies.strip()
    replies = [r.strip() for r in (replies or []) if r and r.strip()]
    if not replies:
        return ""
    return replies[int(hashlib.sha256(comment_id.encode()).hexdigest(), 16) % len(replies)]


def load_dm_state() -> dict:
    state = load_json(DM_STATE_FILE, None) or {}
    state.setdefault("comments", {})
    return state


def prune(state: dict, now: dt.datetime) -> None:
    cutoff = now - dt.timedelta(days=KEEP_LOG_DAYS)
    for cid in list(state["comments"]):
        at = parse_ts(state["comments"][cid].get("at"))
        if at and at < cutoff:
            del state["comments"][cid]


def recent_media(ig, ig_id: str, now: dt.datetime) -> list[dict]:
    data = ig.call("GET", f"{ig_id}/media", {"fields": "id,timestamp,comments_count",
                                             "limit": MEDIA_LIMIT}).get("data", [])
    oldest = now - dt.timedelta(days=MEDIA_MAX_AGE_DAYS)
    out = []
    for m in data:
        ts = parse_ts(m.get("timestamp"))
        if ts and ts < oldest:
            continue
        if m.get("comments_count", 1) == 0:
            continue
        out.append(m)
    return out


def comments_on(ig, media_id: str) -> list[dict]:
    out, params = [], {"fields": "id,text,timestamp,username", "limit": 50}
    for _ in range(COMMENT_PAGES):
        page = ig.call("GET", f"{media_id}/comments", params)
        out += page.get("data", [])
        after = (page.get("paging") or {}).get("cursors", {}).get("after")
        if not after or not (page.get("paging") or {}).get("next"):
            break
        params = {**params, "after": after}
    return out


def send_private_reply(ig, ig_id: str, comment_id: str, text: str) -> dict:
    # retries=0: a retried send could reach the person twice
    return ig.call("POST", f"{ig_id}/messages", {"recipient": json.dumps({"comment_id": comment_id}),
                                                 "message": json.dumps({"text": text})}, retries=0)


def send_public_reply(ig, comment_id: str, text: str) -> None:
    ig.call("POST", f"{comment_id}/replies", {"message": text}, retries=0)


def run(ig, ig_id: str, username: str, cfg: dict, state: dict, now: dt.datetime, dry_run: bool) -> list[str]:
    """Handle every new keyword comment. Returns the summary lines. Changes `state` unless dry_run."""
    dm = cfg.get("dm", {})
    keywords = list(dm.get("links", {}))
    window = dt.timedelta(days=int(dm.get("lookback_days", 7)))
    replies = dm.get("public_reply")
    lines, sent, failed = [], 0, 0
    answered = {v.get("who") for v in state["comments"].values() if v.get("who")}

    try:
        media = recent_media(ig, ig_id, now)
    except ApiError as e:
        if e.code in SETUP_CODES:
            raise ApiError(f"{e}\n{PERMISSION_HELP}", e.error) from None
        raise

    for m in media:
        try:
            comments = comments_on(ig, m["id"])
        except ApiError as e:
            if e.code in SETUP_CODES:
                raise ApiError(f"{e}\n{PERMISSION_HELP}", e.error) from None
            lines.append(f"Couldn't read comments on post {m['id']}: {e}")
            continue
        for c in comments:
            cid = str(c.get("id", ""))
            if not cid or cid in state["comments"]:
                continue
            if username and (c.get("username") or "").lower() == username.lower():
                continue  # the account's own comments and replies
            keyword = find_keyword(c.get("text"), keywords)
            if not keyword:
                continue
            ts = parse_ts(c.get("timestamp"))
            if ts and now - ts > window:
                continue  # Instagram no longer allows a private reply
            who = person_key(m["id"], c.get("username"))
            if who and who in answered:
                continue  # this person already got a DM for this post
            text = message_for(keyword, dm)
            if dry_run:
                lines.append(f"Would DM the {keyword} link to the commenter on comment {cid}.")
                sent += 1
                if who:
                    answered.add(who)
                continue
            try:
                send_private_reply(ig, ig_id, cid, text)
            except ApiError as e:
                if e.code in SETUP_CODES:
                    raise ApiError(f"{e}\n{PERMISSION_HELP}", e.error) from None
                state["comments"][cid] = {"keyword": keyword, "status": "failed", "who": who,
                                          "at": now.isoformat(timespec="seconds"), "error": str(e)[:200]}
                lines.append(f"Couldn't DM comment {cid} ({keyword}): {e}")
                failed += 1
                continue
            state["comments"][cid] = {"keyword": keyword, "status": "sent", "who": who,
                                      "at": now.isoformat(timespec="seconds")}
            if who:
                answered.add(who)
            sent += 1
            public_reply = pick_public_reply(replies, cid)
            if public_reply:
                try:
                    send_public_reply(ig, cid, public_reply)
                except ApiError as e:
                    lines.append(f"DM sent, but the public reply on comment {cid} failed: {e}")

    verb = "Would send" if dry_run else "Sent"
    lines.insert(0, f"{verb} {sent} DM{'s' if sent != 1 else ''}" + (f", {failed} failed." if failed else "."))
    return lines


def main() -> int:
    cfg = load_config()
    dm = cfg.get("dm", {})
    dry_run = os.environ.get("DRY_RUN", "0").lower() in ("1", "true", "yes")
    if not dm.get("enabled", False) and not dry_run:  # a dry run works even while DMs are off, to test the setup
        summary("Keyword DMs are off (config.json \"dm.enabled\"). Nothing sent.")
        return 0
    if not dm.get("links"):
        raise SystemExit("config.json \"dm.links\" is empty: add a keyword and its link, e.g. \"TIMELINE\".")

    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("IG_ACCESS_TOKEN is missing. Add it under Settings > Secrets and variables > Actions.")

    now = now_utc()
    state = load_dm_state()
    ig, ig_id, username = connect(cfg, token)
    print(f"Connected to @{username} (account {ig_id})")

    try:
        lines = run(ig, ig_id, username, cfg, state, now, dry_run)
    finally:
        if not dry_run:  # keep the log of DMs already sent, even if a later one stopped the run
            prune(state, now)
            save_json(DM_STATE_FILE, state)
    if dry_run:
        lines.append("DRY RUN: nothing was sent and the log wasn't changed.")
    for line in lines:
        summary(line)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as e:
        print(f"::error::{e}")
        sys.exit(1)
