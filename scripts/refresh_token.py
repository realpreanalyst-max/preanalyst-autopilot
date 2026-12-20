"""Keep an Instagram-login token alive by refreshing it and saving it back into the IG_ACCESS_TOKEN secret.

Only tokens that start with IG need this. They come from the older "API setup with Instagram login",
last 60 days, and can be refreshed once they are at least 24 hours old.

Tokens from Meta's Unified login (what new apps get since late October 2026) start with EAA and,
with expiration set to Never, don't expire. For those this script does nothing and succeeds.

.github/workflows/refresh-token.yml runs it every Monday.

Environment
  IG_ACCESS_TOKEN  the current token (GitHub secret)
  GH_TOKEN         only for IG tokens: a fine-grained GitHub token with "Secrets: read and write"
                   on this repo (secret GH_PAT)
  REPO             owner/repo (the workflow passes github.repository)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

URL = "https://graph.instagram.com/refresh_access_token"


def note(line: str) -> None:
    print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def main() -> int:
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    repo = os.environ.get("REPO", "").strip()
    if not token:
        print("::error::IG_ACCESS_TOKEN secret is missing.")
        return 1
    if not token.startswith("IG"):
        note("This token comes from Meta's Unified login and doesn't expire, so there's nothing to refresh.")
        return 0
    if not os.environ.get("GH_TOKEN"):
        print("::error::GH_PAT secret is missing, so the refreshed token can't be saved. See the README, step 5.")
        return 1

    query = urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token})
    try:
        with urllib.request.urlopen(f"{URL}?{query}", timeout=60) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"::error::Instagram refused the refresh (HTTP {e.code}): {body[:300]}")
        print("If the token already expired, generate a new one in the Meta app dashboard (README, step 3).")
        return 1

    new = data["access_token"]
    print(f"::add-mask::{new}")
    days = int(data.get("expires_in", 0)) // 86400
    subprocess.run(["gh", "secret", "set", "IG_ACCESS_TOKEN", "--repo", repo],
                   input=new.encode(), check=True)
    note(f"Instagram token refreshed and saved. Valid for about {days} more days.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
