If the merge conflicts, `git -C "$mwt" merge --abort`, remove the
worktree, and report the conflicting files instead of reviewing: a review of
a merge that cannot happen yet is a review of the wrong code.
