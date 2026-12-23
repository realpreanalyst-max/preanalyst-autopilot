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

    def test_one_a_day_after_the_set_time(self):
        ny = dt.timezone(dt.timedelta(hours=-5))
        queue = {**QUEUE, "not_before": "12:00"}
        at = lambda d, h: dt.datetime(2026, 12, d, h, 5, tzinfo=ny)  # noqa: E731
        state = {"reels": {"a": {"posted_at": "2026-12-24T02:00:00+0000"}}}  # 9 PM on the 23rd in New York
        self.assertIsNone(pr.next_reel(queue, state, at(23, 22))[0])
        self.assertIsNone(pr.next_reel(queue, state, at(24, 11))[0])
        self.assertEqual(pr.next_reel(queue, state, at(24, 12))[0]["id"], "b")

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
