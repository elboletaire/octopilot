"""The registry base is healed when origin no longer has it (a base deleted upstream),
and discovery prefers develop only when origin has it."""
import unittest
from unittest import mock

# tests first: it points scan at a scratch state before scan is imported.
import tests  # noqa: F401
import engine
import scan
from tests.fake import fake_world

SLUG = "vocdoni/vocdoni-app"
PATH = "/clones/vocdoni-app"


class FakeGit:
    """sh() fake: the refs origin has, and the calls made."""

    def __init__(self, refs):
        self.refs = set(refs)
        self.calls = []

    def __call__(self, args, cwd=None, timeout=60):
        self.calls.append(args)
        if args[:3] == ["git", "rev-parse", "--verify"]:
            ref = args[-1].removeprefix("refs/remotes/")
            return (0, "", "") if ref in self.refs else (1, "", "")
        if args[:3] == ["git", "fetch", "--prune"]:
            return 0, "", ""
        return 1, "", "unexpected"


def state_with(base):
    return {"registry": {SLUG: {"path": PATH, "base": base}}}


class RegistryBaseTest(unittest.TestCase):
    def test_base_present_is_returned_without_a_fetch(self):
        git = FakeGit({"origin/develop"})
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo") as resolve:
            self.assertEqual(scan.registry_base(state, SLUG), "develop")
        resolve.assert_not_called()
        self.assertFalse(any("fetch" in c for c in git.calls))
        self.assertEqual(state["registry"][SLUG]["base"], "develop")

    def test_missing_base_is_fetched_pruned_and_re_resolved(self):
        git = FakeGit({"origin/main"})
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo",
                                  return_value=(SLUG, "main")) as resolve:
            self.assertEqual(scan.registry_base(state, SLUG), "main")
        self.assertIn(["git", "fetch", "--prune", "origin"], git.calls)
        resolve.assert_called_once_with(PATH)
        self.assertEqual(state["registry"][SLUG]["base"], "main")

    def test_still_missing_after_re_resolve_exits_with_a_clear_message(self):
        git = FakeGit(set())
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo",
                                  return_value=(SLUG, "develop")):
            with self.assertRaises(SystemExit) as cm:
                scan.registry_base(state, SLUG)
        msg = str(cm.exception)
        self.assertIn(SLUG, msg)
        self.assertIn("origin/develop is gone", msg)

    def test_unresolvable_after_fetch_exits(self):
        git = FakeGit(set())
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo", return_value=None):
            with self.assertRaises(SystemExit):
                scan.registry_base(state, SLUG)
        self.assertEqual(state["registry"][SLUG]["base"], "develop")


class ResolveRepoBaseTest(unittest.TestCase):
    def resolve(self, ls_remote_code, local_ref=False):
        def git(args, cwd=None, timeout=60):
            if args[:2] == ["git", "ls-remote"]:
                return ls_remote_code, "", ""
            return (0, "", "") if local_ref else (1, "", "")
        with mock.patch.object(scan, "gh_json", return_value={
                "nameWithOwner": SLUG, "defaultBranchRef": {"name": "main"}}), \
                mock.patch.object(scan, "sh", side_effect=git):
            return scan.resolve_repo(PATH)

    def test_develop_on_origin_is_the_base(self):
        self.assertEqual(self.resolve(0), (SLUG, "develop"))

    def test_deleted_develop_falls_back_to_the_default_branch(self):
        self.assertEqual(self.resolve(2, local_ref=True), (SLUG, "main"))

    def test_unreachable_origin_uses_the_local_develop_ref(self):
        self.assertEqual(self.resolve(128, local_ref=True), (SLUG, "develop"))

    def test_unreachable_origin_without_a_local_develop_ref_is_main(self):
        self.assertEqual(self.resolve(128, local_ref=False), (SLUG, "main"))


class RegistryBaseNonStrictTest(unittest.TestCase):
    def test_still_missing_returns_the_stored_base_without_raising(self):
        git = FakeGit(set())
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo",
                                  return_value=(SLUG, "develop")):
            self.assertEqual(scan.registry_base(state, SLUG, strict=False), "develop")
        self.assertEqual(state["registry"][SLUG]["base"], "develop")

    def test_healed_base_is_returned_when_not_strict(self):
        git = FakeGit({"origin/main"})
        state = state_with("develop")
        with mock.patch.object(scan, "sh", side_effect=git), \
                mock.patch.object(scan, "resolve_repo",
                                  return_value=(SLUG, "main")):
            self.assertEqual(scan.registry_base(state, SLUG, strict=False), "main")


class HealedBaseSavedTest(unittest.TestCase):
    def test_cleanup_stores_the_healed_base(self):
        state = dict(scan.EMPTY, **state_with("develop"), handled_merges=[])
        state["items"] = {f"{SLUG}#7": {"session": None, "worktree": None}}
        saved = []
        with mock.patch.object(scan, "sh", side_effect=FakeGit({"origin/main"})), \
                mock.patch.object(scan, "resolve_repo", return_value=(SLUG, "main")), \
                mock.patch.object(scan, "backend_for", return_value=None), \
                mock.patch.object(scan, "kill_parked", return_value=None), \
                mock.patch.object(scan, "siblings", return_value=[]), \
                mock.patch.object(scan, "log_event"), \
                mock.patch.object(scan, "save", side_effect=lambda st: saved.append(
                    st["registry"][SLUG]["base"])):
            r = scan.cleanup_item(state, f"{SLUG}#7")
        self.assertEqual(r["base"], "main")
        self.assertEqual(saved, ["main"])

    def test_go_heals_the_base_before_the_stack_walk(self):
        # fake_world gives this test its own scratch state files.
        with fake_world(), \
                mock.patch.object(scan, "sh", side_effect=FakeGit({"origin/main"})), \
                mock.patch.object(scan, "resolve_repo", return_value=(SLUG, "main")):
            scan.save(dict(scan.EMPTY, registry=state_with("develop")["registry"]))
            self.assertEqual(engine._base(SLUG), "main")
            self.assertEqual(scan.load()["registry"][SLUG]["base"], "main")


if __name__ == "__main__":
    unittest.main()
