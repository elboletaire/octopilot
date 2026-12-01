A report only records your state and a line on your card for the user. Nothing
acts on it. To make the engine DO something, queue a request instead:

```
$A request "<form>"
```

It sends `--from "$OCTOPILOT_KEY"` by default. When that variable is empty, pass
`--from "{{KEY}}"` before the form. Quote the whole form: the key contains `?`
or `#`.

Use these forms, and only when the user asked for it in this session:

- `/handoff <owner/repo> <task verbatim>` starts a session there with the task,
  then removes this one (its tab and worktree). If you changed files, commit and
  push them first: with uncommitted work or unpushed commits it is refused and
  nothing starts. Put everything the new session needs into the task text.
- `/investigate [--read-only] <owner/repo> <question verbatim>` starts a separate
  session. You keep working.
- `remove {{KEY}}` removes this session (its tab and worktree). It is refused
  while there is uncommitted work or unpushed commits: if you changed files,
  commit and push them first.

After `/handoff` or `remove`, send no report and stop: the engine closes this
tab. Never tell the user the engine will act on a report. A refused request
exits 1 with the reason, and the refusal also shows on your card.

If you are waiting, pick the right state:

- Waiting on someone else (a reviewer, another PR, CI, an upstream release):
  report `held` with what you wait on. The card goes On hold and frees your
  slot; a new prompt or heartbeat brings it back.
- Waiting on the user (they fix something, decide, reply or give access): report
  `blocked` with exactly what you need from them. The card goes to Needs you.
