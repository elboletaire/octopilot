If the merge conflicts, do not review yet: a review of a merge that cannot
happen is a review of the wrong code. Rebase `{{BRANCH}}` onto
`origin/{{BASE}}` first:

1. `git -C "$mwt" merge --abort`, `git worktree remove --force "$mwt"` and
   `rm -rf "$(dirname "$mwt")"`.
2. In this worktree, `git rebase origin/{{BASE}}`.
3. Resolve what is mechanical. A conflict that needs a judgement call -- one
   where resolving it means guessing at intent rather than combining the two
   changes -- is `blocked`: stop, leave the rebase in progress, and report
   exactly which files and hunks you could not resolve. Do not guess.
4. Run the full test suite and linter. If they fail after the rebase, fix
   them.
5. `git push --force-with-lease={{BRANCH}}:<the head you last saw on GitHub>`.
   That head is `$head`, the one you pushed or synced to before this merge.
   If the push is rejected, someone else pushed to `{{BRANCH}}`: push nothing
   more and report `blocked`. Otherwise arm step 1's CI wait for the new
   head.
6. Build the merge result again with the commands above: they fetch
   `{{BASE}}` again and print a new `head`, `base` and `mwt`. If that merge
   conflicts too, `{{BASE}}` moved meanwhile: repeat from 1, once. If the
   merge still conflicts after the second rebase in this round, report
   `blocked`.
