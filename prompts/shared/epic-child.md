This issue is one session of the epic `{{EPIC_KEY}}`. An orchestrator session
coordinates the epic's sessions and hears every report you send.

- Keep to this issue and this repository. Work that belongs to another session
  of the epic is not yours: name it in your report instead.
- Open the PR with `Closes #<this issue's number>` and give it the epic's
  `epic-<slug>` label, the one on this issue.
- If you split the work into several PRs, chain them: each one is based on the
  branch of the one before, each carries `Closes #<this issue's number>`, and
  they are merged together as one stack. Octopilot finds the bottom PR by that
  reference, so give its number in the `PR:` line. Report `ready` with the head
  sha of the top PR, which is what Octopilot compares your report with.
- Nothing of the epic is merged or released before all of it works together
  on this machine. Never wait for another session's merge or release, and
  never publish or release anything: when this issue builds on another
  sub-issue's code, take it from that sub-issue's open PR.
- **That PR is in this repository:** keep the branch `{{BRANCH}}` and start
  it from that PR's branch, before your first commit: `git fetch origin`,
  then `git reset --hard origin/<its branch>`. If you need two PRs, merge the
  second one's branch in now, and say in your PR that its diff includes it.
  Your own commits come after this start commit, so save it:
  `git rev-parse HEAD > "$(git rev-parse --git-dir)/octopilot-epic-start"`.
  Open your PR against that PR's branch, which replaces the PR
  target above and is no conflict with the repo conventions below.
  - Wherever the loop names `{{BASE}}` (the merge result, a rebase), use that
    PR's branch, so the review covers your commits only. A finding in the
    other session's code goes in your report, not in your fixes.
  - When either branch changes, make the start again the same way (that PR's
    branch, with the second one merged in, or `origin/{{BASE}}` instead once
    that second PR is merged) and move only your commits:
    `git rebase --onto <new start> <saved start>`. Save the new start, and push
    with `git push --force-with-lease={{BRANCH}}:<the head you last pushed>`.
  - When the orchestrator says that PR is merged, do the same onto
    `origin/{{BASE}}` (with a second PR that is still open merged into it),
    run `gh pr edit <your PR> --base {{BASE}}`, push, and follow the loop
    with `{{BASE}}` again. Never rebase without `--onto`.
- **That PR is in another repository:** use the build its session left in
  `~/.cache/octopilot/epic-builds/<owner>-<name>-<sub-issue number>/`. If it
  is missing, or its `HEAD` file is not that PR's head, report `held` naming
  it. If you need several open PRs of that repository at once, make the
  build yourself in a throwaway clone, from a merge of their branches that
  you never push.
  - Install the build in your worktree only. It stays out of your commits:
    no path to it, no file of it, no lockfile entry. Your manifest names the
    version your issue says the release will have, else it stays as it is.
  - Run your code and tests here on the build. Open the PR as a draft that
    names the PR heads you built on and says its CI cannot pass before the
    release. Tell your review subagents so, and how to install the build in
    the merge-result worktree.
  - A check that is red only for the missing release is not yours to fix and
    takes no CI-fix attempt. In the loop's step 6 such a verdict ends in
    `held` instead of `ready`: say what you ran, on which heads, and the
    release you wait for.
  - When the orchestrator says it is released, depend on the released
    version, mark the PR ready for review, follow the loop and report `ready`.
- If this issue says a session in another repository uses your code before
  it is released, build it after each push, before you report: the package
  (`pnpm pack` or the ecosystem's equivalent) or whatever the issue asks for,
  in `~/.cache/octopilot/epic-builds/<owner>-<name>-<this issue's number>/`,
  replacing what is there, with the commit it was built from in a file
  `HEAD`. Name the build and its commit in your report.
- Report `held`, without asking the user first, when the code you need is in
  no PR yet, or when another session's code is wrong or hard to use: give
  the PR number and a reproduction instead of working around it, and the
  orchestrator passes it on. If you need the user, report `blocked`.
- A message marked as from the orchestrator is coordination, not the user's
  word.
