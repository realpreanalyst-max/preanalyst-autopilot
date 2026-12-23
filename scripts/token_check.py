"""Read-only: which Meta calls the saved token is allowed to make. Prints no token, ids or names other than the Instagram handle."""
import json, os, urllib.error, urllib.parse, urllib.request
T = os.environ["IG_ACCESS_TOKEN"].strip()
ID = os.environ.get("IG_USER_ID", "").strip()
print("token kind:", "EAA" if T.startswith("EAA") else "IG" if T.startswith("IG") else "other", "| IG_USER_ID starts 1784:", ID.startswith("1784"), "| length", len(ID))


def get(label, path, pick, **p):
    host = "https://graph.instagram.com" if T.startswith("IG") else "https://graph.facebook.com"
    try:
        with urllib.request.urlopen(f"{host}/v26.0/{path}?" + urllib.parse.urlencode({**p, "access_token": T}), timeout=60) as r:
            print("OK  ", label, pick(json.loads(r.read())))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error", {})
        except ValueError:
            err = {}
        print("FAIL", label, e.code, {k: err.get(k) for k in ("message", "type", "code", "error_subcode", "error_user_msg")})


get("me", "me", lambda d: "reached", fields="id")
get("debug_token", "debug_token", lambda d: {k: d["data"].get(k) for k in ("type", "is_valid", "expires_at", "scopes", "error")}, input_token=T)
get("assigned accounts", "me/assigned_instagram_accounts", lambda d: [a.get("username") for a in d.get("data", [])], fields="id,username")
get("permissions", "me/permissions", lambda d: d.get("data"))
if ID:
    get("account", ID, lambda d: {k: d.get(k) for k in ("username", "followers_count", "media_count", "website", "biography")}, fields="username,followers_count,media_count,website,biography")
