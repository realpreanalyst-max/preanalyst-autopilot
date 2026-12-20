"""Publish the next due post to Instagram through Instagram's official API.

Runs every evening from .github/workflows/post.yml. Standard library only.

It works with both kinds of token Meta hands out:
  - Unified login, what new Meta apps get since late October 2026: a system-user token that
    starts with EAA, used on graph.facebook.com. With expiration set to Never it never expires.
  - Instagram login, on older apps: a token that starts with IG, used on graph.instagram.com.
    It lasts 60 days, and .github/workflows/refresh-token.yml renews it.

Environment
  IG_ACCESS_TOKEN  the token (GitHub secret)
  IG_USER_ID       the Instagram account ID: the 17-digit number starting 1784 that the Meta
                   dashboard shows under your username. Optional; looked up from the token when empty.
  IMAGE_BASE_URL   public URL where this repo's files are served, ending in /
                   (the workflow fills in https://raw.githubusercontent.com/<owner>/<repo>/<branch>/)
  DRY_RUN=1        check the token, the account and the images, show the next post, post nothing
  POST_ID=p07      post this one now, whatever its date
  FORCE_DATE=YYYY-MM-DD   pretend today is this date (for testing)

Rules
  - Posts go out in date order, at most one a day. A date is the earliest a post may go out,
    so if the autopilot starts late it works through the backlog one post a day.
  - A post with "expires" in the past is skipped and logged, never posted late.
  - config.json "paused": true stops everything until you set it back to false.
  - The posting log lives in content/state.json; the workflow commits it after each run.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import (RENDERED, STATE_FILE, full_caption, load_config, load_json, load_posts, load_state,  # noqa: E402
                 parse_date, plain, save_json, today, validate)

FB_HOST = "https://graph.facebook.com"
IG_HOST = "https://graph.instagram.com"
POLL_SECONDS = 3
POLL_TRIES = 40
RETRY_SECONDS = 5
TRANSIENT_CODES = {1, 2}          # Meta's "unknown error" and "service temporarily unavailable"
NOT_READY_CODE = 9007             # "media is not ready to be published": wait and try again

ACCOUNT_HELP = ("Put the Instagram account ID in a GitHub secret named IG_USER_ID. Find it in the Meta app "
                "dashboard: Use cases, Customize, API setup with Unified login, then the Generate access tokens "
                "table. It's the long number under your username (17 digits, starting 1784).")


class ApiError(Exception):
    def __init__(self, message: str, error: dict | None = None):
        super().__init__(message)
        self.error = error or {}

    @property
    def code(self):
        return self.error.get("code")


def graph_host(token: str, configured: str | None = None) -> str:
    """Unified login and Facebook login tokens (EAA...) use graph.facebook.com; Instagram login tokens (IG...) don't."""
    if configured and configured.strip().lower() not in ("", "auto"):
        return configured.strip()
    return IG_HOST if token.startswith("IG") else FB_HOST


class Instagram:
    def __init__(self, token: str, host: str, version: str):
        self.token, self.host, self.version = token, host.rstrip("/"), version

    @property
    def instagram_login(self) -> bool:
        return "graph.instagram.com" in self.host

    def call(self, method: str, path: str, params: dict | None = None, retries: int = 2) -> dict:
        url = f"{self.host}/{self.version}/{path.lstrip('/')}"
        query = urllib.parse.urlencode({**(params or {}), "access_token": self.token})
        for attempt in range(retries + 1):
            if method == "GET":
                req = urllib.request.Request(f"{url}?{query}", method="GET")
            else:
                req = urllib.request.Request(url, data=query.encode(), method="POST")
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")
                try:
                    err = json.loads(body).get("error", {})
                except ValueError:
                    err = {"message": body[:300]}
                transient = e.code >= 500 or err.get("is_transient") or err.get("code") in TRANSIENT_CODES
                if transient and attempt < retries:
                    time.sleep(RETRY_SECONDS * (attempt + 1))
                    continue
                raise ApiError(f"Instagram API {e.code}: {err.get('message', 'unknown error')} "
                               f"(type {err.get('type')}, code {err.get('code')})", err) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < retries:
                    time.sleep(RETRY_SECONDS * (attempt + 1))
                    continue
                raise ApiError(f"Couldn't reach Instagram: {e}") from None
        raise ApiError("Instagram didn't answer.")  # not reached

    def lookup(self, handle: str = "") -> tuple[str, str] | None:
        """Find the Instagram account this token can post to: (account id, username), or None."""
        if self.instagram_login:
            me = self.call("GET", "me", {"fields": "user_id,username"})
            return str(me.get("user_id") or me["id"]), me.get("username", "")
        found: list[tuple[str, str]] = []
        try:  # Unified login: the accounts shared with the token's system user
            data = self.call("GET", "me/assigned_instagram_accounts", {"fields": "id,username"}).get("data", [])
            found += [(str(a["id"]), a.get("username", "")) for a in data if a.get("id")]
        except ApiError:
            pass
        if not found:
            try:  # Facebook login: the Instagram account linked to each Facebook Page
                pages = self.call("GET", "me/accounts",
                                  {"fields": "instagram_business_account{id,username}"}).get("data", [])
                for page in pages:
                    acct = page.get("instagram_business_account") or {}
                    if acct.get("id"):
                        found.append((str(acct["id"]), acct.get("username", "")))
            except ApiError:
                pass
        if not found:
            return None
        for acct in found:
            if handle and acct[1].lower() == handle.lower():
                return acct
        if len(found) == 1:
            return found[0]
        names = ", ".join(f"@{u} ({i})" for i, u in found)
        raise ApiError(f"This token reaches several Instagram accounts: {names}. Put the right ID in the "
                       "IG_USER_ID secret.")

    def account(self, configured_id: str = "", handle: str = "") -> tuple[str, str]:
        """The account to post to: IG_USER_ID when it works, otherwise whatever the token reaches."""
        if configured_id:
            try:
                info = self.call("GET", configured_id, {"fields": "id,username"})
                return configured_id, info.get("username", "")
            except ApiError as e:
                problem = e
            found = self.lookup(handle)
            if found:
                print(f"::warning::IG_USER_ID ({configured_id}) doesn't work with this token, but the token "
                      f"reaches @{found[1]}. Using it. Put {found[0]} in the IG_USER_ID secret.")
                return found
            raise ApiError(f"IG_USER_ID ({configured_id}) isn't an Instagram account this token can post to "
                           f"({problem}). Check the number. {ACCOUNT_HELP}", problem.error)
        found = self.lookup(handle)
        if not found:
            raise ApiError("Couldn't find the Instagram account this token posts to. " + ACCOUNT_HELP)
        return found

    def wait(self, container_id: str, label: str) -> None:
        for _ in range(POLL_TRIES):
            status = self.call("GET", container_id, {"fields": "status_code"}).get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise ApiError(f"{label}: container {container_id} ended with status {status}")
            time.sleep(POLL_SECONDS)
        raise ApiError(f"{label}: container {container_id} was not ready after {POLL_SECONDS * POLL_TRIES}s")


def now_local(cfg: dict) -> dt.datetime:
    return dt.datetime.now(ZoneInfo(cfg.get("timezone", "America/New_York")))


def posted_today(state: dict, day: dt.date, cfg: dict) -> bool:
    tz = ZoneInfo(cfg.get("timezone", "America/New_York"))
    for entry in state["posts"].values():
        if entry.get("status") == "posted" and entry.get("posted_at"):
            if dt.datetime.fromisoformat(entry["posted_at"]).astimezone(tz).date() == day:
                return True
    return False


def pick(posts: list[dict], state: dict, day: dt.date, cfg: dict, forced: str | None = None) -> dict | None:
    if forced:
        match = [p for p in posts if p["id"] == forced]
        if not match:
            raise SystemExit(f"No post with id {forced!r} in content/posts.json")
        return match[0]
    for p in sorted(posts, key=lambda p: (p["date"], p["id"])):
        entry = state["posts"].get(p["id"], {})
        if entry.get("status") in ("posted", "skipped"):
            continue
        if parse_date(p["date"]) > day:
            return None
        expires = parse_date(p.get("expires"))
        if expires and expires < day:
            state["posts"][p["id"]] = {"status": "skipped", "reason": f"expired on {expires}",
                                       "at": now_local(cfg).isoformat(timespec="seconds")}
            print(f"Skipped {p['id']}: it expired on {expires} before it could go out.")
            continue
        return p
    return None


def next_up(posts: list[dict], state: dict) -> dict | None:
    """The next post in the queue, due or not."""
    waiting = [p for p in posts if state["posts"].get(p["id"], {}).get("status") not in ("posted", "skipped")]
    return min(waiting, key=lambda p: (p["date"], p["id"])) if waiting else None


def image_urls(post: dict, base: str) -> tuple[list[str], list[str]]:
    manifest = load_json(RENDERED / post["id"] / "manifest.json")
    if not manifest:
        raise SystemExit(f"{post['id']} has no rendered slides. Run the 'Render slides' workflow first.")
    if len(manifest["slides"]) != len(post["slides"]):
        raise SystemExit(f"{post['id']}: rendered slides are out of date. Run the 'Render slides' workflow.")
    if not base:
        raise SystemExit("IMAGE_BASE_URL is empty, so Instagram has nowhere to fetch the images from.")
    base = base if base.endswith("/") else base + "/"
    urls = [f"{base}rendered/{post['id']}/{s['file']}?v={manifest['hash']}" for s in manifest["slides"]]
    alts = [s["alt"] for s in manifest["slides"]]
    return urls, alts


def check_urls(urls: list[str]) -> list[str]:
    """Instagram downloads each slide from its URL, so each one must load for anyone. Returns the problems."""
    problems = []
    for u in urls:
        req = urllib.request.Request(u, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                ctype = r.headers.get("Content-Type", "")
                if "jpeg" not in ctype:
                    problems.append(f"{u} is served as {ctype!r}; Instagram needs JPEG.")
        except urllib.error.HTTPError as e:
            problems.append(f"{u} doesn't load (HTTP {e.code}). Is the repo public, with the rendered folder pushed?")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            problems.append(f"{u} doesn't load ({e}).")
    return problems


def already_on_instagram(ig: Instagram, ig_id: str, post: dict) -> dict | None:
    """Guard against double posting when a run published but its log commit failed."""
    try:
        recent = ig.call("GET", f"{ig_id}/media", {"fields": "id,caption,permalink,timestamp", "limit": 5})
    except ApiError:
        return None
    head = post["caption"].strip()[:80]
    for m in recent.get("data", []):
        if (m.get("caption") or "").strip().startswith(head):
            return m
    return None


def publish(ig: Instagram, ig_id: str, post: dict, urls: list[str], alts: list[str]) -> dict:
    caption = full_caption(post)
    use_alt = True

    def create(params: dict) -> str:
        nonlocal use_alt
        if use_alt and "alt_text" in params:
            try:
                return ig.call("POST", f"{ig_id}/media", params)["id"]
            except ApiError as e:
                if e.code != 100:
                    raise
                print("Instagram rejected alt text on this item; posting without it.")
                use_alt = False
        params = {k: v for k, v in params.items() if k != "alt_text"}
        return ig.call("POST", f"{ig_id}/media", params)["id"]

    if len(urls) == 1:
        container = create({"image_url": urls[0], "caption": caption, "alt_text": alts[0]})
    else:
        children = []
        for i, (u, a) in enumerate(zip(urls, alts), 1):
            children.append(create({"image_url": u, "is_carousel_item": "true", "alt_text": a}))
            print(f"  uploaded slide {i}/{len(urls)}")
        for i, c in enumerate(children, 1):
            ig.wait(c, f"slide {i}")
        container = ig.call("POST", f"{ig_id}/media", {"media_type": "CAROUSEL",
                                                       "children": ",".join(children),
                                                       "caption": caption})["id"]
    ig.wait(container, "post")
    for attempt in range(5):
        try:
            media_id = ig.call("POST", f"{ig_id}/media_publish", {"creation_id": container})["id"]
            break
        except ApiError as e:
            if e.code != NOT_READY_CODE or attempt == 4:
                raise
            time.sleep(RETRY_SECONDS * 2)
    try:
        info = ig.call("GET", media_id, {"fields": "permalink,timestamp"})
    except ApiError:
        info = {}
    return {"media_id": media_id, "permalink": info.get("permalink")}


def summary(line: str) -> None:
    print(line)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n\n")


def connect(cfg: dict, token: str) -> tuple[Instagram, str, str]:
    ig = Instagram(token, graph_host(token, cfg.get("graph_host")), cfg.get("graph_version", "v26.0"))
    ig_id, username = ig.account(os.environ.get("IG_USER_ID", "").strip(), cfg.get("handle", ""))
    return ig, ig_id, username


def handle_mismatch(cfg: dict, username: str) -> str | None:
    handle = cfg.get("handle", "")
    if username and handle and username.lower() != handle.lower():
        return (f"The slides say @{handle} but this account is @{username}. Change \"handle\" in config.json "
                f"to {username!r} on GitHub and the slides re-render themselves in a few minutes.")
    return None


def dry_run(cfg: dict, posts: list[dict], state: dict, day: dt.date, forced: str | None) -> int:
    """Check the whole setup without posting: token, account, images, and the post that's next."""
    state = copy.deepcopy(state)  # a dry run changes nothing
    lines, ok = [], True

    if not forced and cfg.get("one_post_per_day", True) and posted_today(state, day, cfg):
        lines.append(f"Already posted today ({day}), so tonight's run will skip.")
    post = pick(posts, state, day, cfg, forced)
    if not post:
        post = next_up(posts, state)
        if not post:
            summary("DRY RUN. The queue is empty. Add posts to content/posts.json.")
            return 0
        lines.append(f"Nothing is due today ({day}). The next post is dated {post['date']}.")

    base = os.environ.get("IMAGE_BASE_URL") or cfg.get("image_base_url", "")
    urls, alts = image_urls(post, base)
    lines.append(f"Next post: {post['id']}, dated {post['date']}, {len(urls)} slides: "
                 f"\"{plain(post['slides'][0].get('title', ''))}\"")

    problems = check_urls(urls)
    if problems:
        ok = False
        lines += ["Images: Instagram couldn't load these:"] + [f"  {p}" for p in problems[:3]]
    else:
        lines.append(f"Images: all {len(urls)} slides load from a public link.")

    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        lines.append("Instagram: the IG_ACCESS_TOKEN secret is missing, so the connection wasn't checked.")
        ok = ok and os.environ.get("GITHUB_ACTIONS") != "true"
    else:
        try:
            ig, ig_id, username = connect(cfg, token)
            lines.append(f"Instagram: connected to @{username or '?'} (account {ig_id}) through "
                         f"{urllib.parse.urlparse(ig.host).netloc}.")
            mismatch = handle_mismatch(cfg, username)
            if mismatch:
                lines.append("Warning: " + mismatch)
            try:
                quota = ig.call("GET", f"{ig_id}/content_publishing_limit", {"fields": "quota_usage,config"})
                used = (quota.get("data") or [{}])[0].get("quota_usage")
                if used is not None:
                    lines.append(f"Publishing: allowed. API posts used in the last 24 hours: {used} of 100.")
            except ApiError as e:
                lines.append(f"Warning: couldn't read the posting quota ({e}). That usually means the token lacks "
                             "the instagram_content_publish permission: add it to the configuration in the Meta "
                             "dashboard and generate a new token.")
        except ApiError as e:
            ok = False
            lines.append(f"Instagram: {e}")

    lines.append("DRY RUN: nothing was posted." if ok else "DRY RUN: nothing was posted. Fix the problem above, "
                 "then run it again.")
    for line in lines:
        summary(line)
    print("\nFirst image:", urls[0])
    print("\nCaption:\n" + full_caption(post))
    return 0 if ok else 1


def main() -> int:
    cfg = load_config()
    if cfg.get("paused") or os.environ.get("PAUSED") == "1":
        summary("Autopilot is paused (config.json \"paused\": true). Nothing posted.")
        return 0

    posts = load_posts()
    problems = [e for p in posts for e in validate(p, cfg)]
    if problems:
        raise SystemExit("content/posts.json has problems:\n  " + "\n  ".join(problems))

    state = load_state()
    day = parse_date(os.environ.get("FORCE_DATE")) or today(cfg)
    forced = os.environ.get("POST_ID") or None
    if os.environ.get("DRY_RUN", "0").lower() in ("1", "true", "yes"):
        return dry_run(cfg, posts, state, day, forced)

    if not forced and cfg.get("one_post_per_day", True) and posted_today(state, day, cfg):
        summary(f"Already posted today ({day}). Next post goes out tomorrow.")
        return 0

    post = pick(posts, state, day, cfg, forced)
    if not post:
        save_json(STATE_FILE, state)
        upcoming = next_up(posts, state)
        summary(f"Nothing due today. Next up: {upcoming['id']} on {upcoming['date']}." if upcoming
                else "The queue is empty. Add posts to content/posts.json.")
        return 0

    base = os.environ.get("IMAGE_BASE_URL") or cfg.get("image_base_url", "")
    urls, alts = image_urls(post, base)

    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("IG_ACCESS_TOKEN is missing. Add it under Settings > Secrets and variables > Actions.")
    bad = check_urls(urls)
    if bad:
        raise SystemExit("Instagram can't load the slides:\n  " + "\n  ".join(bad))

    ig, ig_id, username = connect(cfg, token)
    print(f"Connected to @{username} (account {ig_id})")
    mismatch = handle_mismatch(cfg, username)
    if mismatch:
        print("::warning::" + mismatch)

    try:
        quota = ig.call("GET", f"{ig_id}/content_publishing_limit", {"fields": "quota_usage,config"})
        used = (quota.get("data") or [{}])[0].get("quota_usage")
        if used is not None:
            print(f"API posts used in the last 24 hours: {used}")
    except ApiError:
        pass

    existing = already_on_instagram(ig, ig_id, post)
    if existing:
        state["posts"][post["id"]] = {"status": "posted", "media_id": existing["id"],
                                      "permalink": existing.get("permalink"),
                                      "posted_at": existing.get("timestamp") or now_local(cfg).isoformat(timespec="seconds"),
                                      "note": "found already published; log repaired"}
        save_json(STATE_FILE, state)
        summary(f"{post['id']} was already on Instagram. Log repaired, nothing re-posted.")
        return 0

    print(f"Posting {post['id']}: {plain(post['slides'][0].get('title', ''))[:70]}")
    result = publish(ig, ig_id, post, urls, alts)
    state["posts"][post["id"]] = {"status": "posted", **result,
                                  "posted_at": now_local(cfg).isoformat(timespec="seconds")}
    save_json(STATE_FILE, state)
    summary(f"Posted {post['id']}: {result.get('permalink') or result['media_id']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as e:
        print(f"::error::{e}")
        print("If it says the token is invalid or expired, generate a new token in the Meta app dashboard "
              "(README, step 3) and paste it into the IG_ACCESS_TOKEN secret.")
        sys.exit(1)
