A report only records your state and a line on your card for the user. Nothing
acts on it. To make the engine DO something, queue a request instead:

```
$A request --from "{{KEY}}" "<form>"
```

Always pass `--from "{{KEY}}"`. `--from` defaults to `$OCTOPILOT_KEY`, so a request
is queued as the user's (and skips the check on your own key) only when that
variable is unset: a worker started before this change, or one whose terminal does
not carry it. Always quote the whole form. Keys contain `?`, `#` or `!`, and a task
text may contain `"`, `$` or backticks: single-quote the form, or escape those
characters, so the shell passes the words through unchanged.

Use these forms, and only when the user asked for it in this session:

- `/investigate [--name <slug>] [--title "<title>"] [--read-only] <owner/repo> <question verbatim>`
  starts a separate session there. You keep working.
- `/handoff [--name <slug>] [--title "<title>"] <owner/repo> <task verbatim>` starts a
  session there with the task, then removes this one (its tab and worktree). Put
  everything the new session needs into the task text. Use it when the work moves
  there entirely.
- `remove {{KEY}}` removes this session (its tab and worktree).

Always pass `--name` and `--title` with both. `--name` is 2-5 words in kebab-case
saying what the work is (`ci-e2e-fixes`), never the first words of the task.
`--title` is a plain title of at most 60 characters. Neither is part of the
question or task text, which goes verbatim after the repo. The title is always
double-quoted and contains no `"`.

`/handoff` and `remove` are refused while there is uncommitted work or unpushed
commits. If you changed files, commit and push them first. A wrong form is refused
at once (exit 1). The unsaved-work check runs when the engine takes the request, so
make sure `git status` is clean and everything is pushed before you queue it. A
later refusal shows on your card.

After `/handoff` or `remove`, send no report and stop: the engine closes this
tab. Never tell the user the engine will act on a report.

Pick the state by who has to act next:

- `blocked`: the user has to act before you can go on (they fix something, decide,
  reply, give access, resolve issues). Report `blocked` with exactly what you need
  from them. The card goes to Needs you. This holds even when the user told you to
  wait for them.

  A turn that ends on a question your work waits on is `blocked` too, wherever the
  user wrote to you (your own tab included) and at any step of your loop: ask it,
  then report `blocked` with the question as the one line, before the turn ends. A
  reply that asks them nothing needs no report, and neither does an offer of extra
  work once you are `ready`: that report stands.
- `held`: you are paused on something outside this session that is not the user's
  action (another PR to merge first, an upstream release, someone other than the
  user), and the user agreed to park it. Report `held` with what you wait on. Only
  a new prompt (the user's message, or new PR feedback) brings you back. The card goes On hold.
- `ready`: your work is finished, even if a reviewer still has to look at it.
  Never use `held` for CI or reviews.
