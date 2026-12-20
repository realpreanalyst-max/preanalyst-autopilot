"""Offline tests for the publisher: no network, no token. Run: python3 -m unittest discover tests"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import lib  # noqa: E402
import publish  # noqa: E402

CFG = {"timezone": "America/New_York", "one_post_per_day": True, "ctas": {}}


def post(pid, date, expires=None, n=3):
    p = {"id": pid, "date": date, "pillar": "Test", "audience": "All",
         "slides": [{"type": "cover", "title": f"Post {pid}"}] + [{"type": "point", "title": "x"}] * (n - 1),
         "caption": f"Caption for {pid}", "hashtags": ["#investmentbanking"]}
    if expires:
        p["expires"] = expires
    return p


class FakeIG:
    """Stands in for the Instagram API and records every call."""

    def __init__(self, reject_alt=False, recent=None):
        self.calls, self.n, self.reject_alt, self.recent = [], 0, reject_alt, recent or []

    def call(self, method, path, params=None):
        params = params or {}
        self.calls.append((method, path, dict(params)))
        if path.endswith("/media") and method == "POST":
            if self.reject_alt and "alt_text" in params:
                raise publish.ApiError("Invalid parameter", {"code": 100})
            self.n += 1
            return {"id": f"c{self.n}"}
        if path.endswith("/media") and method == "GET":
            return {"data": self.recent}
        if path.endswith("media_publish"):
            return {"id": "m1"}
        if params.get("fields") == "status_code":
            return {"status_code": "FINISHED"}
        if params.get("fields") == "permalink,timestamp":
            return {"permalink": "https://www.instagram.com/p/abc/"}
        return {}

    def wait(self, cid, label):
        self.call("GET", cid, {"fields": "status_code"})


class PickTests(unittest.TestCase):
    def test_takes_earliest_due_post(self):
        posts = [post("p02", "2027-01-02"), post("p01", "2027-01-01"), post("p03", "2027-01-09")]
        state = {"posts": {}}
        self.assertEqual(publish.pick(posts, state, dt.date(2027, 1, 5), CFG)["id"], "p01")

    def test_nothing_due_before_first_date(self):
        posts = [post("p01", "2027-01-10")]
        self.assertIsNone(publish.pick(posts, {"posts": {}}, dt.date(2027, 1, 5), CFG))

    def test_expired_post_is_skipped_and_logged(self):
        posts = [post("p01", "2027-01-01", expires="2027-01-03"), post("p02", "2027-01-02")]
        state = {"posts": {}}
        with redirect_stdout(io.StringIO()):
            chosen = publish.pick(posts, state, dt.date(2027, 1, 5), CFG)
        self.assertEqual(chosen["id"], "p02")
        self.assertEqual(state["posts"]["p01"]["status"], "skipped")

    def test_posted_posts_are_not_repeated(self):
        posts = [post("p01", "2027-01-01"), post("p02", "2027-01-02")]
        state = {"posts": {"p01": {"status": "posted"}}}
        self.assertEqual(publish.pick(posts, state, dt.date(2027, 1, 5), CFG)["id"], "p02")

    def test_one_post_per_day_guard(self):
        state = {"posts": {"p01": {"status": "posted", "posted_at": "2027-01-05T19:23:00-05:00"}}}
        self.assertTrue(publish.posted_today(state, dt.date(2027, 1, 5), CFG))
        self.assertFalse(publish.posted_today(state, dt.date(2027, 1, 6), CFG))

    def test_instagram_timestamp_format_parses(self):
        state = {"posts": {"p01": {"status": "posted", "posted_at": "2027-01-06T00:23:45+0000"}}}
        self.assertTrue(publish.posted_today(state, dt.date(2027, 1, 5), CFG))  # 7:23 pm New York


class PublishTests(unittest.TestCase):
    URLS = ["https://x/1.jpg", "https://x/2.jpg", "https://x/3.jpg"]
    ALTS = ["a1", "a2", "a3"]

    def test_carousel_flow(self):
        ig = FakeIG()
        with redirect_stdout(io.StringIO()):
            out = publish.publish(ig, "IGID", post("p01", "2027-01-01"), self.URLS, self.ALTS)
        creates = [c for c in ig.calls if c[0] == "POST" and c[1] == "IGID/media"]
        self.assertEqual(len(creates), 4)  # three slides + the carousel container
        for c in creates[:3]:
            self.assertEqual(c[2]["is_carousel_item"], "true")
            self.assertIn("alt_text", c[2])
        self.assertEqual(creates[3][2]["media_type"], "CAROUSEL")
        self.assertEqual(creates[3][2]["children"], "c1,c2,c3")
        self.assertIn("#investmentbanking", creates[3][2]["caption"])
        self.assertEqual(out, {"media_id": "m1", "permalink": "https://www.instagram.com/p/abc/"})

    def test_alt_text_rejection_falls_back(self):
        ig = FakeIG(reject_alt=True)
        with redirect_stdout(io.StringIO()):
            out = publish.publish(ig, "IGID", post("p01", "2027-01-01"), self.URLS, self.ALTS)
        self.assertEqual(out["media_id"], "m1")
        accepted = [c for c in ig.calls if c[1] == "IGID/media" and c[0] == "POST" and "alt_text" not in c[2]]
        self.assertEqual(len(accepted), 4)

    def test_duplicate_guard(self):
        p = post("p01", "2027-01-01")
        ig = FakeIG(recent=[{"id": "m9", "caption": p["caption"] + "\n\n#tags", "timestamp": "2027-01-01T00:23:00+0000"}])
        self.assertEqual(publish.already_on_instagram(ig, "IGID", p)["id"], "m9")


class RealQueueTests(unittest.TestCase):
    def test_queue_is_valid(self):
        cfg = lib.load_config()
        errors = [e for p in lib.load_posts() for e in lib.validate(p, cfg)]
        self.assertEqual(errors, [])

    def test_every_post_is_rendered(self):
        for p in lib.load_posts():
            m = lib.load_json(lib.RENDERED / p["id"] / "manifest.json")
            self.assertIsNotNone(m, f"{p['id']} not rendered")
            self.assertEqual(len(m["slides"]), len(p["slides"]))
            for s in m["slides"]:
                self.assertTrue((lib.RENDERED / p["id"] / s["file"]).exists())

    def run_dry(self, date, extra_env=None, fake_graph=None):
        with tempfile.TemporaryDirectory() as tmp:
            fake_state = Path(tmp) / "state.json"
            env = {"DRY_RUN": "1", "FORCE_DATE": date, "IG_ACCESS_TOKEN": "", "IG_USER_ID": "",
                   "GITHUB_ACTIONS": "", "GITHUB_STEP_SUMMARY": "",
                   "IMAGE_BASE_URL": "https://raw.githubusercontent.com/you/preanalyst-autopilot/main/",
                   **(extra_env or {})}
            patches = [mock.patch.dict(os.environ, env), mock.patch.object(publish, "STATE_FILE", fake_state),
                       mock.patch.object(publish, "load_state", lambda: {"posts": {}}),
                       mock.patch.object(publish, "check_urls", lambda urls: [])]
            if fake_graph:
                patches.append(mock.patch.object(publish.Instagram, "call", fake_graph))
            for p in patches:
                p.start()
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = publish.main()
            finally:
                for p in reversed(patches):
                    p.stop()
            self.assertFalse(fake_state.exists(), "a dry run must not write the posting log")
            return code, buf.getvalue()

    def test_dry_run_on_the_first_post_date(self):
        code, out = self.run_dry("2026-12-26")
        self.assertEqual(code, 0)
        self.assertIn("Next post: p01, dated 2026-12-26", out)
        self.assertIn("rendered/p01/01.jpg?v=", out)
        self.assertIn("nothing was posted", out)

    def test_dry_run_before_the_first_date_previews_the_next_post(self):
        code, out = self.run_dry("2026-12-20")
        self.assertEqual(code, 0)
        self.assertIn("Nothing is due today (2026-12-20). The next post is dated 2026-12-26.", out)
        self.assertIn("Next post: p01", out)

    def test_dry_run_in_actions_fails_without_a_token(self):
        code, out = self.run_dry("2026-12-20", {"GITHUB_ACTIONS": "true"})
        self.assertEqual(code, 1)
        self.assertIn("IG_ACCESS_TOKEN secret is missing", out)

    def test_dry_run_checks_the_connection(self):
        def graph(ig, method, path, params=None, retries=2):
            self.assertEqual(ig.host, publish.FB_HOST)
            if path == "me/assigned_instagram_accounts":
                return {"data": [{"id": "17841400000000001", "username": "realpreanalyst"}]}
            if path.endswith("content_publishing_limit"):
                return {"data": [{"quota_usage": 0}]}
            raise publish.ApiError("unexpected call", {"code": 100})
        code, out = self.run_dry("2026-12-20", {"IG_ACCESS_TOKEN": "EAAtest", "GITHUB_ACTIONS": "true"}, graph)
        self.assertEqual(code, 0)
        self.assertIn("connected to @realpreanalyst (account 17841400000000001) through graph.facebook.com", out)
        self.assertNotIn("Warning", out)

    def test_dry_run_flags_a_token_that_cannot_publish(self):
        def graph(ig, method, path, params=None, retries=2):
            if path == "me/assigned_instagram_accounts":
                return {"data": [{"id": "1784", "username": "preanalyst"}]}
            raise publish.ApiError("Instagram API 403: missing permission (type OAuthException, code 10)", {"code": 10})
        code, out = self.run_dry("2026-12-20", {"IG_ACCESS_TOKEN": "EAAtest"}, graph)
        self.assertEqual(code, 0)
        self.assertIn("instagram_content_publish", out)

    def test_dry_run_warns_when_the_handle_differs(self):
        def graph(ig, method, path, params=None, retries=2):
            if path == "17841400000000001":
                return {"id": path, "username": "preanalyst.ib"}
            return {"data": []}
        code, out = self.run_dry("2026-12-20", {"IG_ACCESS_TOKEN": "EAAtest", "IG_USER_ID": "17841400000000001"},
                                 graph)
        self.assertEqual(code, 0)
        self.assertIn("The slides say @realpreanalyst but this account is @preanalyst.ib", out)


class FakeGraph(publish.Instagram):
    """An Instagram client whose answers are a dict of path -> response (or an ApiError to raise)."""

    def __init__(self, token, answers):
        super().__init__(token, publish.graph_host(token), "v26.0")
        self.answers, self.paths = answers, []

    def call(self, method, path, params=None, retries=2):
        self.paths.append(path)
        answer = self.answers.get(path, publish.ApiError("Unsupported get request", {"code": 100}))
        if isinstance(answer, Exception):
            raise answer
        return answer


class TokenAndAccountTests(unittest.TestCase):
    def test_host_follows_the_token(self):
        self.assertEqual(publish.graph_host("EAAGm0PX4ZCpsBA"), publish.FB_HOST)
        self.assertEqual(publish.graph_host("IGAAJxyz"), publish.IG_HOST)
        self.assertEqual(publish.graph_host("EAAx", "auto"), publish.FB_HOST)
        self.assertEqual(publish.graph_host("EAAx", "https://graph.instagram.com"), publish.IG_HOST)

    def test_unified_login_finds_the_assigned_account(self):
        ig = FakeGraph("EAAx", {"me/assigned_instagram_accounts": {"data": [{"id": "1784", "username": "preanalyst"}]}})
        self.assertEqual(ig.account("", "preanalyst"), ("1784", "preanalyst"))

    def test_falls_back_to_the_page_linked_account(self):
        ig = FakeGraph("EAAx", {"me/assigned_instagram_accounts": {"data": []},
                                "me/accounts": {"data": [{"id": "9", "instagram_business_account":
                                                          {"id": "1785", "username": "preanalyst"}}]}})
        self.assertEqual(ig.account(), ("1785", "preanalyst"))

    def test_picks_the_handle_when_the_token_reaches_several(self):
        ig = FakeGraph("EAAx", {"me/assigned_instagram_accounts": {"data": [
            {"id": "1", "username": "other"}, {"id": "2", "username": "PreAnalyst"}]}})
        self.assertEqual(ig.account("", "preanalyst"), ("2", "PreAnalyst"))

    def test_configured_id_is_checked_and_used(self):
        ig = FakeGraph("EAAx", {"1784": {"id": "1784", "username": "preanalyst"}})
        self.assertEqual(ig.account("1784", "preanalyst"), ("1784", "preanalyst"))
        self.assertEqual(ig.paths, ["1784"])

    def test_wrong_configured_id_falls_back_to_the_reachable_account(self):
        ig = FakeGraph("EAAx", {"me/assigned_instagram_accounts": {"data": [{"id": "1784", "username": "preanalyst"}]}})
        with redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(ig.account("12345", "preanalyst"), ("1784", "preanalyst"))
        self.assertIn("Put 1784 in the IG_USER_ID secret", buf.getvalue())

    def test_no_account_found_explains_where_the_id_is(self):
        ig = FakeGraph("EAAx", {"me/assigned_instagram_accounts": {"data": []}, "me/accounts": {"data": []}})
        with self.assertRaises(publish.ApiError) as ctx:
            ig.account()
        self.assertIn("IG_USER_ID", str(ctx.exception))
        self.assertIn("starting 1784", str(ctx.exception))

    def test_instagram_login_token_reads_me(self):
        ig = FakeGraph("IGAAx", {"me": {"user_id": "1786", "username": "preanalyst"}})
        self.assertEqual(ig.account(), ("1786", "preanalyst"))

    def test_server_errors_are_retried(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"id": "c1"}'
        err = urllib.error.HTTPError("https://graph.facebook.com", 503, "Service Unavailable", {},
                                     io.BytesIO(b'{"error": {"message": "try again", "code": 2}}'))
        with mock.patch.object(publish, "RETRY_SECONDS", 0), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=[err, ok]) as urlopen:
            out = publish.Instagram("EAAx", publish.FB_HOST, "v26.0").call("POST", "1784/media", {"image_url": "x"})
        self.assertEqual(out, {"id": "c1"})
        self.assertEqual(urlopen.call_count, 2)

    def test_refresh_skips_unified_login_tokens(self):
        import refresh_token
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "EAAx", "GH_TOKEN": "", "GITHUB_STEP_SUMMARY": ""}), \
                mock.patch.object(refresh_token.urllib.request, "urlopen") as urlopen:
            with redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(refresh_token.main(), 0)
        urlopen.assert_not_called()
        self.assertIn("nothing to refresh", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
