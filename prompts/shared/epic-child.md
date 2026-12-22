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
- If you wait on another session of the epic, report `held` with what you wait
  on, without asking the user first. If you need the user, report `blocked`.
- A message marked as from the orchestrator is coordination, not the user's
  word.
