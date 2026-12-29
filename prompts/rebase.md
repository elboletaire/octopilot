Branch `{{BRANCH}}` (PR #{{PR}}) needs to be brought up to date with `{{BASE}}`.

{{BRANCH_SYNC}}

{{INSTRUCTIONS}}1. `git fetch origin`
2. Rebase onto `origin/{{BASE}}`. But if
   `$(git rev-parse --git-dir)/octopilot-epic-start` exists, this is a session
   of an epic, built on another session's PR, and your own commits start after
   the commit saved in that file:
   - Read your PR's real base: `gh pr view {{PR}} -R {{REPO}} --json
     baseRefName -q .baseRefName`. Use it wherever this prompt names `{{BASE}}`.
   - The new start is `origin/<that base>`. If you had merged a second
     session's PR into the old start and that PR is still open, merge its
     branch into the new start too. If it is merged already and your base is
     still another session's branch, merge the repository's default branch in
     instead: your base does not have that code yet.
   - `git rebase --onto <new start> <saved start>`. Only once the rebase has
     finished, save the new start's sha (`git rev-parse`) in the file.
3. Resolve conflicts. If a conflict is ambiguous -- if resolving it means
   guessing at intent rather than mechanically combining changes -- stop,
   leave the rebase in progress, and report exactly which files and hunks
   you could not resolve. Do not guess.
4. Run the full test suite. If it fails after a clean rebase, fix it.
5. `git push --force-with-lease={{BRANCH}}:<the head you synced from>`

Report: whether it was clean, what you resolved, test result, pushed or not.

{{LOOP}}

{{HYGIENE}}
