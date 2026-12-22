"""HOME_REPOS entries that are clone folders: registered like a scanned clone, and
their slug is a home repo. Slug entries keep working as they did."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import SCRATCH, fake
import scan

# The real build_registry: fake_world patches it, so keep a handle on the original.
REAL_BUILD_REGISTRY = scan.build_registry


def make_clone(path, slug):
    """A git clone at path whose `gh repo view` answers slug."""
    os.makedirs(os.path.join(path, ".git"))
    GITHUB[path] = slug


def make_worktree(path):
    """A worktree: its .git is a file, not a directory."""
    os.makedirs(path)
    with open(os.path.join(path, ".git"), "w") as fh:
        fh.write("gitdir: elsewhere\n")


GITHUB = {}


def gh_repo_view(args, cwd=None, default=None):
    """gh_json fake: `gh repo view` answers the slug of the clone in cwd."""
    if args[:2] == ["repo", "view"] and cwd in GITHUB:
        return {"nameWithOwner": GITHUB[cwd],
                "defaultBranchRef": {"name": "main"}}
    return default


class HomeFolderTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="home-folders-", dir=SCRATCH)
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.group = os.path.join(self.root, "group")  # the CLONE_ROOTS folder
        os.makedirs(self.group)
        self.outside = os.path.join(self.home, "src", "manga-downloader")
        make_clone(self.outside, "manga/manga-downloader")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(GITHUB.clear)
        for patcher in (
                mock.patch.dict(os.environ, {"HOME": self.home}),
                mock.patch.object(scan, "CLONE_ROOTS", [self.group]),
                mock.patch.object(scan, "CLONE_PREFER", []),
                mock.patch.object(scan, "NEW_IGNORED", []),
                mock.patch.object(scan, "gh_json", gh_repo_view),
                mock.patch.object(scan, "sh", lambda *a, **k: (0, "", ""))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def registry(self, homes, old=None, ignored=None):
        with mock.patch.object(scan, "HOME_REPOS", homes):
            return REAL_BUILD_REGISTRY(old or {}, False, ignored or [])

    def slugs_of(self, reg, homes):
        with mock.patch.object(scan, "HOME_REPOS", homes):
            return scan.home_slugs(reg)

    def test_a_folder_outside_the_roots_is_registered_and_a_home_repo(self):
        homes = [self.outside]
        reg = self.registry(homes)
        self.assertEqual(reg, {"manga/manga-downloader": {
            "path": self.outside, "base": "develop", "folders": [self.outside]}})
        self.assertEqual(self.slugs_of(reg, homes), ["manga/manga-downloader"])

    def test_a_slug_entry_is_still_a_home_repo(self):
        reg = self.registry(["acme/app"])
        self.assertEqual(reg, {})
        self.assertEqual(self.slugs_of(reg, ["acme/app"]), ["acme/app"])

    def test_a_home_folder_inside_the_roots_is_its_own_clone(self):
        inside = os.path.join(self.group, "sonor")
        make_clone(inside, "acme/sonor")
        reg = self.registry([inside])
        self.assertEqual(reg["acme/sonor"], {
            "path": inside, "base": "develop", "folders": [inside]})
        self.assertEqual(self.slugs_of(reg, [inside]), ["acme/sonor"])

    def test_a_worktree_folder_is_skipped_with_a_note(self):
        wt = os.path.join(self.home, "wt")
        make_worktree(wt)
        homes = [wt]
        reg = self.registry(homes)
        self.assertEqual(reg, {})
        self.assertEqual(self.slugs_of(reg, homes), [])
        with mock.patch.object(scan, "HOME_REPOS", homes):
            self.assertEqual(scan.home_skipped(reg),
                             [f"HOME_REPOS {wt}: not a git clone, skipped"])

    def test_a_missing_folder_is_skipped_with_a_note(self):
        missing = os.path.join(self.home, "nope")
        with mock.patch.object(scan, "HOME_REPOS", [missing]):
            self.assertEqual(scan.home_skipped({}),
                             [f"HOME_REPOS {missing}: not a git clone, skipped"])

    def test_a_clone_without_a_slug_is_skipped_with_a_note(self):
        orphan = os.path.join(self.home, "orphan")
        os.makedirs(os.path.join(orphan, ".git"))  # a clone gh cannot resolve
        homes = [orphan]
        reg = self.registry(homes)
        self.assertEqual(reg, {})
        self.assertEqual(self.slugs_of(reg, homes), [])
        with mock.patch.object(scan, "HOME_REPOS", homes):
            self.assertEqual(scan.home_skipped(reg),
                             [f"HOME_REPOS {orphan}: no GitHub slug resolved, skipped"])

    def test_a_tilde_is_expanded(self):
        homes = ["~/src/manga-downloader"]
        reg = self.registry(homes)
        self.assertEqual(reg["manga/manga-downloader"]["path"], self.outside)
        self.assertEqual(self.slugs_of(reg, homes), ["manga/manga-downloader"])

    def test_a_new_folder_entry_joins_on_the_next_registry_build(self):
        first = self.registry([])
        self.assertEqual(first, {})
        reg = self.registry([self.outside], old=first)
        self.assertIn("manga/manga-downloader", reg)

    def test_a_removed_folder_entry_leaves_the_registry_and_the_home_repos(self):
        reg = self.registry([self.outside])
        reg = self.registry([], old=reg)
        self.assertEqual(reg, {})
        self.assertEqual(self.slugs_of(reg, []), [])

    def test_a_slug_shaped_entry_under_the_cwd_is_still_a_slug(self):
        cwd = os.getcwd()
        os.makedirs(os.path.join(self.root, "acme", "app", ".git"))
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        reg = self.registry(["acme/app"])
        self.assertEqual(reg, {})
        self.assertEqual(self.slugs_of(reg, ["acme/app"]), ["acme/app"])
        self.assertEqual(scan.home_skipped(reg), [])

    def test_a_folder_that_loses_to_a_preferred_clone_keeps_its_slug(self):
        inside = os.path.join(self.group, "ui-scaffold")
        make_clone(inside, "manga/manga-downloader")
        homes = [self.outside]
        with mock.patch.object(scan, "CLONE_PREFER", [inside]):
            reg = self.registry(homes)
            self.assertEqual(reg["manga/manga-downloader"]["path"], inside)
            self.assertEqual(self.slugs_of(reg, homes), ["manga/manga-downloader"])
            with mock.patch.object(scan, "HOME_REPOS", homes):
                self.assertEqual(scan.home_skipped(reg), [])
            # Known from the cache now: the folder is not probed again.
            with mock.patch.object(scan, "resolve_repo") as probe:
                again = self.registry(homes, old=reg)
            probe.assert_not_called()
            self.assertEqual(again, reg)

    def test_a_home_folder_inside_the_roots_that_loses_keeps_its_slug(self):
        losing = os.path.join(self.group, "vocdoni-app")
        preferred = os.path.join(self.group, "ui-scaffold")
        make_clone(losing, "manga/manga-downloader")
        make_clone(preferred, "manga/manga-downloader")
        homes = [losing]
        with mock.patch.object(scan, "CLONE_PREFER", [preferred]):
            reg = self.registry(homes)
            self.assertEqual(reg["manga/manga-downloader"]["path"], preferred)
            self.assertEqual(self.slugs_of(reg, homes), ["manga/manga-downloader"])
            with mock.patch.object(scan, "HOME_REPOS", homes):
                self.assertEqual(scan.home_skipped(reg), [])
            with mock.patch.object(scan, "resolve_repo") as probe:
                again = self.registry(homes, old=reg)
            probe.assert_not_called()
            self.assertEqual(again, reg)

    def test_a_symlink_to_a_clone_in_the_roots_is_not_probed_again(self):
        inside = os.path.join(self.group, "sonor")
        make_clone(inside, "acme/sonor")
        link = os.path.join(self.home, "sonor-link")
        os.symlink(inside, link)
        homes = [link]
        with mock.patch.object(scan, "resolve_repo", wraps=scan.resolve_repo) as probe:
            reg = self.registry(homes)
        self.assertEqual([c.args[0] for c in probe.call_args_list], [inside])
        self.assertEqual(reg["acme/sonor"]["path"], inside)
        self.assertEqual(self.slugs_of(reg, homes), ["acme/sonor"])
        with mock.patch.object(scan, "HOME_REPOS", homes):
            self.assertEqual(scan.home_skipped(reg), [])

    def test_owners_derive_from_the_folder_slug(self):
        homes = [self.outside]
        reg = self.registry(homes)
        with mock.patch.object(scan, "HOME_REPOS", homes), \
                mock.patch.object(scan, "PR_OWNERS", []):
            self.assertEqual(scan.owners(reg), ["manga"])
            self.assertEqual(scan.pr_scope(reg), ["manga"])


class HomeFolderScanTest(unittest.TestCase):
    """A folder outside the roots: its PRs and its issues are candidates."""

    def test_its_prs_and_issues_are_candidates_with_a_clone_path(self):
        root = tempfile.mkdtemp(prefix="home-scan-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, root, True)
        outside = os.path.join(root, "manga-downloader")
        make_clone(outside, "manga/manga-downloader")
        self.addCleanup(GITHUB.clear)
        pr = {"number": 3, "headRefName": "feat/x", "title": "fix",
              "url": "u", "author": {"login": "someone"}, "assignees": [{"login": "octo-user"}]}
        issue = {"number": 7, "title": "bug", "url": "v",
                 "repo": "manga/manga-downloader"}

        def home_prs(slug):
            return [dict(pr, repo=slug)] if slug == "manga/manga-downloader" else []

        state = {"items": {}}
        with mock.patch.object(scan, "HOME_REPOS", [outside]), \
                mock.patch.object(scan, "CLONE_ROOTS", [os.path.join(root, "group")]), \
                mock.patch.object(scan, "CLONE_PREFER", []), \
                mock.patch.object(scan, "NEW_IGNORED", []), \
                fake.fake_world(gh_json=gh_repo_view, sh=(0, "", ""),
                                build_registry=REAL_BUILD_REGISTRY,
                                home_prs=home_prs,
                                home_issues=lambda slug, me: [dict(issue)]) as world:
            found, _, _, _ = scan.scan(state)
        kinds = {(kind, k) for kind, k, _ in found}
        self.assertIn(("PROPOSE", "manga/manga-downloader#3"), kinds)
        self.assertIn(("PROPOSE", "manga/manga-downloader!7"), kinds)
        self.assertEqual(state["registry"]["manga/manga-downloader"]["path"], outside)
        self.assertEqual([args[0] for args, _ in world.named("home_prs")],
                         ["manga/manga-downloader"])


if __name__ == "__main__":
    unittest.main()
