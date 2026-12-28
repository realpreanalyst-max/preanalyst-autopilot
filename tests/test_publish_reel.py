import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import publish_reel as pr  # noqa: E402

NOW = dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc)
QUEUE = {"hours_between": 3, "reels": [{"id": "a"}, {"id": "b"}]}


class FakeInstagram:
    token, version = "t", "v26.0"

    def __init__(self, recent=()):
        self.recent, self.calls = list(recent), []

    def call(self, method, path, params=None, retries=2):
        self.calls.append((method, path, params))
        if path.endswith("/media") and method == "GET":
            return {"data": self.recent}
        if path.endswith("/media"):
            return {"id": "box", "uri": "https://upload"}
        if path == "box":
            return {"status_code": "FINISHED"}
        if path.endswith("/media_publish"):
            return {"id": "m1"}
        return {"permalink": "https://instagram/reel/x"}


class NextReel(unittest.TestCase):
    def test_order_gap_and_end(self):
        self.assertEqual(pr.next_reel(QUEUE, {"reels": {}}, NOW)[0]["id"], "a")
        posted = lambda h: {"posted_at": (NOW - dt.timedelta(hours=h)).isoformat()}  # noqa: E731
        self.assertIsNone(pr.next_reel(QUEUE, {"reels": {"a": posted(1)}}, NOW)[0])
        self.assertEqual(pr.next_reel(QUEUE, {"reels": {"a": posted(4)}}, NOW)[0]["id"], "b")
        self.assertIsNone(pr.next_reel(QUEUE, {"reels": {"a": posted(9), "b": posted(5)}}, NOW)[0])

    def test_one_reel_for_each_time_of_day(self):
        ny = dt.timezone(dt.timedelta(hours=-5))
        queue = {**QUEUE, "times": ["12:00", "17:00"], "reels": [{"id": x} for x in "abc"]}
        at = lambda h, m=5: dt.datetime(2026, 12, 24, h, m, tzinfo=ny)  # noqa: E731
        pick = lambda now, **done: (pr.next_reel(queue, {"reels": {k: {"posted_at": v.isoformat()} for k, v in done.items()}}, now)[0] or {}).get("id")  # noqa: E731
        eve = at(12) - dt.timedelta(hours=15)
        self.assertIsNone(pick(at(11), a=eve))
        self.assertEqual(pick(at(12), a=eve), "b")
        self.assertIsNone(pick(at(16), a=eve, b=at(12)))
        self.assertEqual(pick(at(17), a=eve, b=at(12)), "c")
        self.assertIsNone(pick(at(17), a=eve, b=at(16)))      # noon's went out late: keep the gap
        self.assertIsNone(pick(at(23), a=at(12), b=at(17)))   # two is the most

    def test_an_extra_goes_out_at_its_time_and_takes_no_slot(self):
        ny = dt.timezone(dt.timedelta(hours=-5))
        at = lambda h, m=5: dt.datetime(2026, 12, 28, h, m, tzinfo=ny)  # noqa: E731
        queue = {**QUEUE, "times": ["12:00", "17:00"], "reels": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "x", "extra_at": at(15, 0).isoformat()}]}
        pick = lambda now, **done: (pr.next_reel(queue, {"reels": {k: {"posted_at": v.isoformat()} for k, v in done.items()}}, now)[0] or {}).get("id")  # noqa: E731
        self.assertIsNone(pick(at(14), a=at(12)))
        self.assertEqual(pick(at(15), a=at(12)), "x")
        self.assertEqual(pick(at(17), a=at(12), x=at(16)), "b")          # an hour after the extra: the daily one still goes
        self.assertEqual(pick(at(17), a=at(12)), "b")                    # both due: the daily one first
        self.assertEqual(pick(at(18), a=at(12), b=at(17)), "x")
        self.assertIsNone(pick(at(20), a=at(12), b=at(17), x=at(18)))

    def test_reads_instagrams_own_time_format(self):
        self.assertEqual(pr.next_reel(QUEUE, {"reels": {"a": {"posted_at": "2026-12-23T01:00:00+0000"}}}, NOW)[0]["id"], "b")


class Main(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "a").mkdir()
        (self.dir / "a" / "caption.txt").write_text("First line\n\nMore")
        (self.dir / "a" / "reel.mp4").write_bytes(b"x")
        (self.dir / "queue.json").write_text(json.dumps({"reels": [{"id": "a"}]}))
        (self.dir / "state.json").write_text('{"reels": {}}')

    def run_main(self, connect, env=None):
        with mock.patch.multiple(pr, REELS=self.dir, STATE=self.dir / "state.json", connect=connect, upload=mock.Mock(),
                                 load_config=lambda: {"handle": "realpreanalyst"}), \
                mock.patch.dict("os.environ", {"DRY_RUN": "0", **(env or {})}):
            code = pr.main()
        return code, json.loads((self.dir / "state.json").read_text())["reels"]

    def test_posts_once_with_ai_label(self):
        ig = FakeInstagram()
        code, done = self.run_main(lambda *a: (ig, "1", "realpreanalyst"))
        self.assertEqual((code, done["a"]["media_id"]), (0, "m1"))
        made = [p for m, path, p in ig.calls if m == "POST" and path == "1/media"]
        self.assertEqual(made[0]["is_ai_generated"], "true")

    def test_never_posts_twice(self):
        ig = FakeInstagram([{"id": "old", "caption": "First line\nx", "timestamp": "2026-12-23T01:00:00+0000"}])
        code, done = self.run_main(lambda *a: (ig, "1", "realpreanalyst"))
        self.assertEqual((code, done["a"]["media_id"]), (0, "old"))
        self.assertFalse([c for c in ig.calls if c[0] == "POST"])

    def test_dry_run_posts_nothing(self):
        ig = FakeInstagram()
        code, done = self.run_main(lambda *a: (ig, "1", "realpreanalyst"), {"DRY_RUN": "1"})
        self.assertEqual((code, done), (0, {}))
        self.assertFalse([c for c in ig.calls if c[1].endswith("media_publish")])

    def test_wrong_account_posts_nothing(self):
        ig = FakeInstagram()
        code, done = self.run_main(lambda *a: (ig, "1", "someoneelse"))
        self.assertEqual((code, done, ig.calls), (1, {}, []))

    def test_blocked_token_waits_quietly(self):
        def refuse(*a):
            raise pr.ApiError("API access blocked.", {"code": 200})
        self.assertEqual(self.run_main(refuse), (0, {}))
        self.assertEqual(self.run_main(refuse, {"DRY_RUN": "1"})[0], 1)

    def test_stalled_upload_gets_a_second_push(self):
        class Stalled(FakeInstagram):
            def call(self, method, path, params=None, retries=2):
                if path == "box":
                    return {"status_code": "FINISHED" if push.call_count > 1 else "IN_PROGRESS"}
                return super().call(method, path, params, retries)
        push = mock.Mock(return_value=False)
        with mock.patch.multiple(pr, upload=push, REELS=self.dir), mock.patch.object(pr.time, "sleep"):
            self.assertEqual(pr.prepare(Stalled(), "1", {"id": "a"}, "c"), "box")
        self.assertEqual(push.call_count, 2)


if __name__ == "__main__":
    unittest.main()
