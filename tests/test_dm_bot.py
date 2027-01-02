"""Offline tests for the keyword DM bot: no network, no token. Run: python3 -m unittest discover tests"""
import datetime as dt
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import dm_bot  # noqa: E402
from publish import ApiError  # noqa: E402

NOW = dt.datetime(2026, 12, 22, 3, 0, tzinfo=dt.timezone.utc)
CFG = {"dm": {"enabled": True,
              "links": {"TIMELINE": "https://t.example/timeline", "PLAYBOOK": "https://t.example/playbook"},
              "messages": {"TIMELINE": "Timeline: {TIMELINE} / Playbook: {PLAYBOOK}",
                           "PLAYBOOK": "Playbook: {PLAYBOOK}"},
              "public_reply": "Sent, check your DMs.",
              "lookback_days": 7}}


def ts(days_ago=0, hours_ago=0):
    return (NOW - dt.timedelta(days=days_ago, hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000")


class FakeIG:
    """Stands in for the Instagram API: one post with the given comments; records every send."""

    def __init__(self, comments, fail_dm=None, fail_reply=False, pages=None):
        self.comments, self.fail_dm, self.fail_reply, self.pages = comments, fail_dm, fail_reply, pages
        self.dms, self.replies, self.calls = [], [], []

    def call(self, method, path, params=None, retries=2):
        params = params or {}
        self.calls.append((method, path, dict(params), retries))
        if path == "1784/media":
            return {"data": [{"id": "m1", "timestamp": ts(1), "comments_count": len(self.comments)},
                             {"id": "m0", "timestamp": ts(3), "comments_count": 0}]}
        if path == "m1/comments":
            if self.pages:
                return self.pages.pop(0)
            return {"data": self.comments}
        if path == "1784/messages":
            cid = json.loads(params["recipient"])["comment_id"]
            if self.fail_dm:
                raise self.fail_dm
            self.dms.append((cid, json.loads(params["message"])["text"]))
            return {"recipient_id": "x", "message_id": "y"}
        if path.endswith("/replies"):
            if self.fail_reply:
                raise ApiError("reply failed", {"code": 100})
            self.replies.append((path.split("/")[0], params["message"]))
            return {"id": "r"}
        raise AssertionError(f"unexpected call {method} {path}")


def comment(cid, text, days_ago=0, user="student1"):
    return {"id": cid, "text": text, "timestamp": ts(days_ago, 1), "username": user}


def fresh_state():
    return {"comments": {}}


class KeywordTests(unittest.TestCase):
    KW = ["TIMELINE", "PLAYBOOK"]

    def test_matches_any_case_and_punctuation(self):
        for text in ("TIMELINE", "timeline!!", "Timeline please", "TIMELINE 🙏", "send the timeline."):
            self.assertEqual(dm_bot.find_keyword(text, self.KW), "TIMELINE", text)

    def test_ignores_longer_words(self):
        for text in ("mytimeline", "deadline", "playback", "i love how these timelines look", "", None, "great post"):
            self.assertIsNone(dm_bot.find_keyword(text, self.KW), text)

    def test_forgives_a_typo_in_a_short_comment(self):
        for text in ("timline", "tiemline", "timelines", "time line pls"):
            self.assertEqual(dm_bot.find_keyword(text, self.KW), "TIMELINE", text)

    def test_first_keyword_wins(self):
        self.assertEqual(dm_bot.find_keyword("playbook or timeline?", self.KW), "PLAYBOOK")

    def test_topic_words_count_only_as_a_request(self):
        keys = list(json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())["dm"]["links"])
        for text, want in {"GPA": "GPA", "gpa please 🙏": "GPA", "can you send me the email": "EMAIL", "technical": "TECHNICALS",
                           "my gpa is a 3.1": None, "any questions?": None, "gas": None, "great questions, timeline": "TIMELINE"}.items():
            self.assertEqual(dm_bot.find_keyword(text, keys), want, text)

    def test_every_real_message_fits_in_a_dm(self):
        dm = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())["dm"]
        for kw in dm["links"]:
            text = dm_bot.message_for(kw, dm)
            self.assertLessEqual(len(text.encode()), 1000, kw)  # Instagram's limit
            self.assertIn(dm["links"][kw], text)

    def test_message_fills_links(self):
        self.assertEqual(dm_bot.message_for("TIMELINE", CFG["dm"]),
                         "Timeline: https://t.example/timeline / Playbook: https://t.example/playbook")


class RunTests(unittest.TestCase):
    def run_bot(self, ig, state=None, dry_run=False, cfg=CFG):
        state = state if state is not None else fresh_state()
        lines = dm_bot.run(ig, "1784", "realpreanalyst", cfg, state, NOW, dry_run)
        return state, lines

    def test_dms_each_keyword_comment_once_with_the_right_link(self):
        ig = FakeIG([comment("c1", "TIMELINE"), comment("c2", "Playbook!", user="student2"), comment("c3", "nice post")])
        state, lines = self.run_bot(ig)
        self.assertEqual(ig.dms, [("c1", "Timeline: https://t.example/timeline / Playbook: https://t.example/playbook"),
                                  ("c2", "Playbook: https://t.example/playbook")])
        self.assertEqual(ig.replies, [("c1", "Sent, check your DMs."), ("c2", "Sent, check your DMs.")])
        self.assertEqual({k: v["status"] for k, v in state["comments"].items()}, {"c1": "sent", "c2": "sent"})
        self.assertEqual(lines[0], "Sent 2 DMs.")

    def test_second_run_sends_nothing_new(self):
        ig = FakeIG([comment("c1", "TIMELINE")])
        state, _ = self.run_bot(ig)
        ig2 = FakeIG([comment("c1", "TIMELINE")])
        self.run_bot(ig2, state)
        self.assertEqual(ig2.dms, [])

    def test_skips_own_comments_and_comments_past_the_window(self):
        ig = FakeIG([comment("c1", "TIMELINE", user="RealPreAnalyst"), comment("c2", "TIMELINE", days_ago=8),
                     comment("c3", "TIMELINE", days_ago=6)])
        self.run_bot(ig)
        self.assertEqual([c for c, _ in ig.dms], ["c3"])

    def test_dry_run_sends_and_logs_nothing(self):
        ig = FakeIG([comment("c1", "TIMELINE")])
        state, lines = self.run_bot(ig, dry_run=True)
        self.assertEqual(ig.dms, [])
        self.assertEqual(ig.replies, [])
        self.assertEqual(state["comments"], {})
        self.assertIn("Would DM the TIMELINE link", lines[1])

    def test_never_retries_a_send(self):
        ig = FakeIG([comment("c1", "TIMELINE")])
        self.run_bot(ig)
        sends = [c for c in ig.calls if c[1] in ("1784/messages", "c1/replies")]
        self.assertTrue(sends)
        self.assertTrue(all(retries == 0 for *_, retries in sends))

    def test_a_person_who_cant_be_messaged_is_logged_and_the_run_goes_on(self):
        ig = FakeIG([comment("c1", "TIMELINE")], fail_dm=ApiError("user unavailable", {"code": 551}))
        state, lines = self.run_bot(ig)
        self.assertEqual(state["comments"]["c1"]["status"], "failed")
        self.assertIn("1 failed", lines[0])

    def test_missing_permission_stops_and_explains(self):
        ig = FakeIG([comment("c1", "TIMELINE")], fail_dm=ApiError("permission", {"code": 10}))
        state = fresh_state()
        with self.assertRaises(ApiError) as cm:
            self.run_bot(ig, state)
        self.assertIn("instagram_manage_messages", str(cm.exception))
        self.assertEqual(state["comments"], {})  # left for the next run

    def test_failed_public_reply_still_counts_the_dm(self):
        ig = FakeIG([comment("c1", "TIMELINE")], fail_reply=True)
        state, lines = self.run_bot(ig)
        self.assertEqual(state["comments"]["c1"]["status"], "sent")
        self.assertTrue(any("public reply" in line for line in lines))

    def test_no_public_reply_when_turned_off(self):
        cfg = {"dm": {**CFG["dm"], "public_reply": ""}}
        ig = FakeIG([comment("c1", "TIMELINE")])
        self.run_bot(ig, cfg=cfg)
        self.assertEqual(len(ig.dms), 1)
        self.assertEqual(ig.replies, [])

    def test_reads_every_page_of_comments(self):
        pages = [{"data": [comment("c1", "nice")], "paging": {"cursors": {"after": "A"}, "next": "https://x"}},
                 {"data": [comment("c2", "TIMELINE")]}]
        ig = FakeIG([], pages=pages)
        ig.comments = [None, None]  # comments_count 2
        self.run_bot(ig)
        self.assertEqual([c for c, _ in ig.dms], ["c2"])
        after = [p for m, path, p, _ in ig.calls if path == "m1/comments"][-1]
        self.assertEqual(after.get("after"), "A")


class PersonAndReplyTests(unittest.TestCase):
    def test_one_dm_per_person_per_post(self):
        ig = FakeIG([comment("c1", "TIMELINE", user="sam"), comment("c2", "PLAYBOOK", user="Sam"),
                     comment("c3", "TIMELINE", user="alex")])
        state = fresh_state()
        dm_bot.run(ig, "1784", "realpreanalyst", CFG, state, NOW, False)
        self.assertEqual([c for c, _ in ig.dms], ["c1", "c3"])
        ig2 = FakeIG([comment("c4", "timeline", user="sam")])
        dm_bot.run(ig2, "1784", "realpreanalyst", CFG, state, NOW, False)
        self.assertEqual(ig2.dms, [])  # same person, same post, a later run

    def test_log_holds_no_usernames(self):
        ig = FakeIG([comment("c1", "TIMELINE", user="sam")])
        state = fresh_state()
        dm_bot.run(ig, "1784", "realpreanalyst", CFG, state, NOW, False)
        self.assertNotIn("sam", json.dumps(state).lower())

    def test_rotating_public_replies_are_stable_per_comment(self):
        replies = ["one", "two", "three"]
        picks = {dm_bot.pick_public_reply(replies, f"c{i}") for i in range(30)}
        self.assertEqual(picks, set(replies))
        self.assertEqual(dm_bot.pick_public_reply(replies, "c7"), dm_bot.pick_public_reply(replies, "c7"))
        self.assertEqual(dm_bot.pick_public_reply("  just one ", "c1"), "just one")
        self.assertEqual(dm_bot.pick_public_reply([], "c1"), "")

    def test_real_config_messages_carry_both_links(self):
        import lib
        dm = lib.load_config()["dm"]
        self.assertIn(dm["links"]["TIMELINE"], dm_bot.message_for("TIMELINE", dm))
        self.assertIn(dm["links"]["PLAYBOOK"], dm_bot.message_for("PLAYBOOK", dm))


class StateTests(unittest.TestCase):
    def test_prune_drops_old_entries(self):
        state = {"comments": {"old": {"at": (NOW - dt.timedelta(days=40)).isoformat()},
                              "new": {"at": (NOW - dt.timedelta(days=2)).isoformat()}}}
        dm_bot.prune(state, NOW)
        self.assertEqual(list(state["comments"]), ["new"])


if __name__ == "__main__":
    unittest.main()
