"""publish <target>: the user's word has the session post the review it drafted. Its
refusals, the slot it waits for, the publishing mark it leaves, and the send that is
dropped once the draft is gone."""
import time
import unittest
from unittest import mock

import scan
from engine import _handle, _request_of, deliver_pending, parse_request
from tests.stand import REPO, RequestCase

K = f"{REPO}#5"
SHA = "5" * 40
NOW = int(time.time())


def draft(**kw):
    d = {"at": NOW - 60, "note": "", "verdict": "approve", "comments": 0,
         "layers": [{"pr": 5, "head": SHA, "event": "APPROVE", "comments": 0,
                     "file": "/nonexistent/payload-5.json"}]}
    d.update(kw)
    return d


def comment_item(**kw):
    it = {"mode": "comment", "pr": 5, "branch": "feat/x", "session": "w1",
          "phase": "idle", "reviewed_sha": SHA, "review_draft": draft()}
    it.update(kw)
    return it


class PublishTest(RequestCase):
    def setUp(self):
        super().setUp()
        self.set(scan, "MAX_ACTIVE", 5)
        self.live = {}

    def set(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def publish(self, text=f"publish {K}", live=None):
        ctx = self.ctx()
        ctx.live = self.live if live is None else live
        return _handle(parse_request(text), ctx)

    def test_publish_sends_the_publish_prompt_and_marks_it_publishing(self):
        self.save({K: comment_item()})
        self.assertEqual(self.publish(), f"{K}: sent publish-review")
        self.assertEqual(self.addresses(), ["herdr:w1"])
        self.assertIn(K, self.texts()[0])
        self.assertIsInstance(scan.load()["items"][K]["review_draft"]["publishing"], int)

    def test_a_publish_on_an_untracked_or_fix_item_is_refused(self):
        self.save({K: comment_item(mode="fix")})
        self.assertEqual(self.publish(f"publish {REPO}#9"),
                         f"publish {REPO}#9 refused: not a tracked comment review")
        self.assertEqual(self.publish(), f"publish {K} refused: not a tracked comment review")
        self.assertEqual(self.addresses(), [])

    def test_a_publish_with_no_draft_is_refused(self):
        self.save({K: comment_item(review_draft=None)})
        self.assertEqual(self.publish(), f"publish {K} refused: no review draft")

    def test_a_publish_with_no_live_agent_is_refused(self):
        self.save({K: comment_item(session=None)})
        self.assertEqual(self.publish(),
                         f"publish {K} refused: no live agent: restore or focus it first")

    def test_a_publish_stamped_moments_ago_is_already_publishing(self):
        self.save({K: comment_item(review_draft=draft(publishing=NOW))})
        self.assertEqual(self.publish(), f"publish {K} refused: already publishing")
        self.assertEqual(self.addresses(), [])

    def test_a_publish_older_than_the_timeout_with_an_idle_agent_is_sent_again(self):
        stamp = NOW - scan.PUBLISH_TIMEOUT_SECS - 60
        self.save({K: comment_item(review_draft=draft(publishing=stamp))})
        self.assertEqual(self.publish(), f"{K}: sent publish-review")

    def test_an_old_publish_with_a_running_agent_is_already_publishing(self):
        stamp = NOW - scan.PUBLISH_TIMEOUT_SECS - 60
        self.save({K: comment_item(review_draft=draft(publishing=stamp))})
        self.assertEqual(self.publish(live={"w1": {"state": "running"}}),
                         f"publish {K} refused: already publishing")

    def test_a_queued_publish_is_already_publishing(self):
        queued = {"key": K, "template": "publish-review", "subs": {"KEY": K},
                  "at": NOW, "tries": 0, "error": None, "reason": "publish"}
        self.save({K: comment_item()}, pending_sends=[queued])
        self.assertEqual(self.publish(), f"publish {K} refused: already publishing")

    def test_a_publish_at_the_cap_queues_and_goes_out_when_a_slot_frees(self):
        self.set(scan, "MAX_ACTIVE", 1)
        other = {"mode": "fix", "branch": "feat/y", "session": "w2", "pr": 9,
                 "phase": "working"}
        self.save({K: comment_item(), f"{REPO}#9": other})
        live = {"w2": {"state": "running"}}
        self.assertEqual(self.publish(live=live),
                         f"{K}: publish queued, waits for a slot (max 1)")
        [entry] = scan.load()["pending_sends"]
        self.assertEqual((entry["reason"], entry["template"]), ("publish", "publish-review"))
        self.assertTrue(entry["user"])
        self.assertEqual(deliver_pending(self.ctx()), [f"{K}: sent"])
        self.assertEqual(scan.load()["pending_sends"], [])
        self.assertIsInstance(scan.load()["items"][K]["review_draft"]["publishing"], int)

    def test_an_agent_may_not_queue_a_publish(self):
        self.save({K: comment_item()})
        line = _handle(_request_of({"text": f"REQUEST publish {K}", "at": 1, "from": K}),
                       self.ctx())
        self.assertTrue(line.startswith("publish refused: "), line)
        self.assertEqual(self.addresses(), [])

    def test_a_queued_publish_whose_draft_is_gone_is_dropped(self):
        entry = {"key": K, "template": "publish-review", "subs": {"KEY": K},
                 "at": NOW, "tries": 0, "error": None, "reason": "publish"}
        self.save({K: comment_item(review_draft=None)}, pending_sends=[entry])
        self.assertEqual(deliver_pending(self.ctx()),
                         [f"{K}: dropped, no draft to publish"])
        self.assertEqual(self.addresses(), [])


if __name__ == "__main__":
    unittest.main()
