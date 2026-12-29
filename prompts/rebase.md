Branch `{{BRANCH}}` (PR #{{PR}}) needs to be brought up to date with `{{BASE}}`.

{{BRANCH_SYNC}}

{{INSTRUCTIONS}}1. `git fetch origin`
2. Rebase onto `origin/{{BASE}}`. If
   `$(git rev-parse --git-dir)/octopilot-epic-start` exists, your own commits
   start after the commit saved in it: use
   `git rebase --onto origin/{{BASE}} <that commit>`, then save the new start
   there (`git rev-parse origin/{{BASE}}`).
3. Resolve conflicts. If a conflict is ambiguous -- if resolving it means
   guessing at intent rather than mechanically combining changes -- stop,
   leave the rebase in progress, and report exactly which files and hunks
   you could not resolve. Do not guess.
4. Run the full test suite. If it fails after a clean rebase, fix it.
5. `git push --force-with-lease={{BRANCH}}:<the head you synced from>`

Report: whether it was clean, what you resolved, test result, pushed or not.

{{LOOP}}

{{HYGIENE}}
