If the merge conflicts, the review still goes ahead, on the PR as it stands.
The author has not rebased yet, and that is not a reason to leave the PR
unreviewed. Then:

1. Note the conflicting files (`git -C "$mwt" diff --name-only --diff-filter=U`),
   `git -C "$mwt" merge --abort`, and remove the worktree (`git worktree remove
   --force "$mwt"` and `rm -rf "$(dirname "$mwt")"`). The cleanup at the end of
   this section is then already done.
2. Compare against the PR's merge-base with `{{BASE}}`, which cannot be combined
   with the PR: `git merge-base origin/{{BASE}} $head`, where `$head` is the PR's
   own head (for a stack, the layer's). Print it and keep it as `$mbase`.
   `git diff $mbase...$head` is what the PR changes. For a stack layer above the
   bottom, its merge-base is the head of the layer below.
3. Read and test the PR at its own head, in the branch worktree at `$head`
   (for a stack, each layer at its own `origin/<branch>` head). Install the
   project's dependencies there and run the tests there.

Wherever this review says `$mwt`, the merge result, or current `{{BASE}}`
(`$base`), read the branch worktree and `$mbase` instead. In particular, the
pass-2 verifier's "pre-existing" rule is judged against the merge-base: a
candidate may be rejected as pre-existing only if the same defect exists at
`$mbase` without the PR.

Do not run `review-base` for this review. It did not run against current
`{{BASE}}`, so recording that base would claim it did. The next review merges
again from scratch, so it tries the merge again.

The posted review opens with this notice, in the body's first lines and before
any finding. The posting rules are otherwise unchanged.

> ⚠ This PR doesn't merge cleanly into current `{{BASE}}` (`<sha7>`): conflicts in `<files>`. This review covers the PR's diff against its merge-base only, not the merged result. Rebase onto `{{BASE}}` for a full review.

`<sha7>` is the first seven characters of `$base`, and `<files>` the conflicting
paths from step 1.

The report's one-line summary says `reviewed diff only: conflicts with {{BASE}}`.
