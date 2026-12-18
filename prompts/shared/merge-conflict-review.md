If the merge conflicts, the review still goes ahead, on the PR as it stands.
The author has not rebased yet, and that is not a reason to leave the PR
unreviewed. Then:

1. Note the conflicting files (`git -C "$mwt" diff --name-only --diff-filter=U`),
   then `git -C "$mwt" merge --abort` and `git -C "$mwt" checkout --detach "$head"`
   (for a stack, `"$top"`, the whole stack applied). `$mwt` is now the PR as it
   stands, not merged into `{{BASE}}`: keep using it everywhere below, and keep
   the cleanup at the end of this section.
2. Compare against the PR's merge-base with `{{BASE}}`, which cannot be combined
   with the PR: `git merge-base origin/{{BASE}} $head`, where `$head` is the PR's
   own head (for a stack, `$top`). Print it and keep it as `$mbase`.
   `git diff $mbase...$head` is what the PR changes. For a stack layer above the
   bottom, its merge-base is the head of the layer below.
3. Dependencies go in `$mwt`, as before, and the tests run there. Nothing is
   installed in the branch worktree.

Wherever this review says the merge result or current `{{BASE}}` (`$base`), it
means the PR at its own head (`$mwt`) and `$mbase`. Tell every subagent that
`$mwt` is the PR at its head, NOT merged into `{{BASE}}`, and give the pass-2
verifier `$mbase` in place of `$base`: a candidate may be rejected as
pre-existing only if the same defect exists at `$mbase` without the PR.

Do not run `review-base` for this review. It did not run against current
`{{BASE}}`, so recording that base would claim it did. The next review merges
again from scratch, so it tries the merge again.

The review body opens with this notice, right after its intro line and before
any finding. The drafting rules are otherwise unchanged.

> ⚠ This PR doesn't merge cleanly into current `{{BASE}}` (`<sha7>`): conflicts in `<files>`. This review covers the PR's diff against its merge-base only, not the merged result. Rebase onto `{{BASE}}` for a full review.

For a stack, every layer's review opens with this notice instead:

> ⚠ This stack doesn't merge cleanly into current `{{BASE}}` (`<sha7>`): conflicts in `<files>`. This review covers each PR's own diff against its merge-base only, not the merged result. Rebase onto `{{BASE}}` for a full review.

`<sha7>` is the first seven characters of `$base`, and `<files>` the conflicting
paths from step 1.

Start the report's first line (or the draft's note) with `reviewed diff only: conflicts with {{BASE}}`.
