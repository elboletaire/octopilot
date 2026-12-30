## Driving your own loop

You own this PR end to end. Nobody polls you and nobody will prompt you again:
after this message you decide what happens next, and you report when you stop.

`A="${OCTOPILOT_DIR:-$HOME/src/octopilot}/scan.sh"`, and your item key is `{{KEY}}`. Always
quote it: it contains `#` (or `?`), which a shell otherwise reads as a
comment and silently truncates the argument.

**After every push**, do this:

1. **Start your CI wait in the background, and keep going.** You need exactly
   one notification -- "the checks have settled" -- so use the `Bash` tool with
   `run_in_background: true` on a job that *exits* when that is true. Do not use
   `Monitor`: that is for a stream of events, and an unbounded command there
   keeps you armed long after the one thing you cared about has happened. The
   job is tied to the sha you pushed: it waits until GitHub shows that sha as
   the PR's head, then until every check is terminal. Set `PR` to this PR's
   number (if you started from an issue, the PR you opened).

   ```
   A="${OCTOPILOT_DIR:-$HOME/src/octopilot}/scan.sh"
   PR=<number>
   sha=$(git rev-parse HEAD)
   tag="$(git rev-parse --git-dir)/octopilot-ci-wait"
   echo "$sha" >| "$tag"
   # The head is read until it is the pushed sha, then once more with the verdict: a push by
   # someone else in between would make the checks those of another commit.
   at_head() { [ "$(gh pr view "$PR" -R {{REPO}} --json headRefOid -q .headRefOid 2>/dev/null)" = "$sha" ]; }
   err=$(mktemp); i=0; start=$(date +%s); v=; seen=
   while :; do
     [ "$(cat "$tag" 2>/dev/null)" = "$sha" ] || { echo "SUPERSEDED ${sha:0:7}"; break; }
     [ -n "$seen" ] || { at_head && seen=1; }
     if [ -n "$seen" ]; then
       s=$(gh pr checks "$PR" -R {{REPO}} --json name,bucket 2>|"$err"); d=
       if [ -n "$s" ] && [ "$s" != "[]" ]; then
         jq -e 'all(.bucket != "pending")' <<<"$s" >/dev/null && d=checks
       elif grep -qi 'no checks reported' "$err" && (( i >= 5 )); then
         d=none
       fi
       if [ -n "$d" ]; then at_head && { v=$d; break; }; seen=; fi
     fi
     if (( $(date +%s) - start > 5400 )); then echo "TIMEOUT ${sha:0:7}"; break; fi
     (( i++ % 10 == 0 )) && [ "$(cat "$tag" 2>/dev/null)" = "$sha" ] &&
       "$A" heartbeat --bg "{{KEY}}" "waiting for CI" >/dev/null 2>&1
     sleep 60
   done
   case $v in
     checks) echo "CI ${sha:0:7}"; jq -r '.[] | "\(.name): \(.bucket)"' <<<"$s" ;;
     none) echo "CI ${sha:0:7}: no checks" ;;
   esac
   rm -f "$err"
   ```

   It exits on **every** terminal outcome -- pass, fail, cancelled, timed out --
   not just success, and its first line is `CI <sha7>`, `SUPERSEDED` or
   `TIMEOUT`. A wait that only ends on success stays silent through a crash, and
   silence is indistinguishable from working.

   Then go straight on to step 2. Do not end your turn here, and do not run
   `gh pr checks` yourself to "see how it's going". The job sends your
   heartbeats while it runs, so send none of your own; if it dies, the
   heartbeats stop and you are reported stalled.

   The notification can arrive at any time, even in the middle of a review
   round. A `CI` line for the head you are on (`git rev-parse --short=7 HEAD`)
   is that head's verdict: note it in one line and carry on. A verdict is
   **red** when any line's bucket is `fail` or `cancel`. A red verdict is acted
   on in step 5 or 6; a pass never holds up a push. `SUPERSEDED`, and a
   `CI` line for an older sha, are ignored. `TIMEOUT` for this head, or no
   output at all, means the wait came back empty: step 6 re-arms it.

2. **A push that only fixed CI claims no round.** If this push came from step 6,
   go back to step 6. Otherwise (a new change, a rebase, feedback or review
   fixes) go to step 3.

3. **Ask for a review round:**

   ```
   $A claim-round "{{KEY}}"
   ```

   - **exit 3, `CAPPED`** -> you are out of rounds. Post **one** PR comment
     summarising what you changed across all rounds, with two separate
     lists: **Blocking, still open** (CONFIRMED blocking findings you could
     not close, or "none") and **Left alone, non-blocking** (CONFIRMED
     findings you deliberately did not fix). The human merges on that first
     list, so never fold a blocking finding into the second. Stop the CI wait
     (see Reporting), report `capped` at once, and stop: do not wait for CI.
     Do not review again. Do not push again.
   - **exit 0, `PROCEED round=N/M`** -> go to 4.

   Never skip this call and never act on a round you were not granted. The cap
   lives in the script, not in this prompt, precisely so it cannot be argued
   with.

4. **Review in two passes, both in fresh subagents.** Never review in this
   conversation: you reviewing your own work carries your own rationalisations
   into the review, and finds less. Use the `Agent` tool: `model: {{FIND_MODEL}}`
   for pass 1 and `model: {{VERIFY_MODEL}}` for pass 2. The review is where the
   thinking happens, so both are pinned regardless of what this session runs on,
   and pass 2 on another model does not repeat pass 1's blind spots.

   Round 1 is the one full review of the whole PR. Every later round reviews
   only what your own fixes changed since round 1 -- re-reviewing the whole PR
   each round just finds fresh nits in the previous round's fixes, forever.

   **Round 1: record the base first.** Before pass 1, save the head you are
   reviewing, so later rounds know where your fixes start:

   ```
   git rev-parse HEAD > "$(git rev-parse --git-dir)/octopilot-review-base"
   ```

   **Every round: review the merge result.** The section below applies to
   each round, rebuilt fresh, since `{{BASE}}` may have moved. A merge
   conflict there is not a review finding: rebase `{{BRANCH}}` as that
   section says, and review the merge result of the rebased head. The
   rebase's push belongs to the round you already hold: arm step 1's CI wait
   for the new head, skip steps 2 and 3, and claim nothing. In round 1, save
   the review base again after the rebase, since the head has changed. Only a
   conflict that needs a judgement call is `blocked` (the round you claimed
   is spent; do not review). Fixes still go on `{{BRANCH}}`, in this
   worktree, never in the merge worktree. This loop posts no inline comments,
   and from round 2 on the scope is the fix range below, not the whole PR.

{{MERGE}}

   **Pass 1 -- candidates (nothing is changed).** In an `Agent` with
   `model: {{FIND_MODEL}}`, give it only the PR number, the branch and the
   merge-result worktree -- no history, no summary of what you already did, no
   defence of your earlier choices.

   *Round 1* -- the whole PR:

   > In worktree <$mwt> ({{REPO}} PR #{{PR}} merged into current
   > `{{BASE}}`), run `{{REVIEW_CMD}} {{REVIEW_LEVEL}} {{PR}}`,
   > without `--fix` and without `--comment`. Return a numbered list of
   > candidate findings: file, line, the claimed defect, and whether it would
   > block a merge. Change nothing and post nothing.

   *Round 2 and later* -- only the fix diff. Read the base back with
   `cat "$(git rev-parse --git-dir)/octopilot-review-base"` -- call it
   `<review-base>`, not to be confused with the merge's `$base`. If a rebase
   has rewritten it (`git merge-base --is-ancestor <review-base> HEAD` fails), use the
   commit on `HEAD` with the same subject line instead; if there is none,
   review the commits you made after round 1 by name. Give the subagent the
   range and the list of findings those commits were meant to fix:

   > On {{REPO}} PR #{{PR}} (branch `{{BRANCH}}`; read and test in worktree
   > <$mwt>, the PR merged into current `{{BASE}}`), review
   > **only** `git diff <review-base>..<$head>` at `{{REVIEW_LEVEL_FOLLOWUP}}` depth --
   > the rest of the PR was already reviewed. These commits were meant to
   > fix: <numbered list of the CONFIRMED findings, file:line and defect>.
   > Check that each one is actually fixed, and that the diff introduces no
   > new defect -- security and correctness first. Do not raise findings on
   > code outside the diff. Return a numbered list of candidate findings:
   > file, line, the claimed defect, and whether it would block a merge.
   > Change nothing and post nothing.

   This pass casts a wide net, so some candidates are false positives.

   **Pass 2 -- verification.** A second, separate subagent
   (`model: {{VERIFY_MODEL}}`) gets only the PR number, the branch, the
   merge-result worktree's path and base sha, and the
   numbered candidate list -- not pass 1's reasoning, and no hint of which
   ones you believe:

   > Verify each candidate finding on {{REPO}} PR #{{PR}} (branch
   > `{{BRANCH}}`) independently, in worktree <$mwt>: the PR merged into
   > current `{{BASE}}` (<$base>). For each one, read the code, trace the
   > call path, and run the tests or a small repro when that settles it. A
   > candidate may be rejected as pre-existing only if the same defect exists
   > at <$base> without the PR; if it appears only once the PR meets code on
   > `{{BASE}}` today, it is the PR's. Return one verdict per candidate:
   > - CONFIRMED -- with the concrete input or state that makes it go wrong,
   >   the file:line, and what you ran or read to confirm it;
   > - REJECTED -- with the reason it does not hold.
   > Do not add new findings. Change nothing and post nothing.

   A candidate with no verdict, or a CONFIRMED without concrete evidence,
   counts as REJECTED.

5. **Nothing CONFIRMED** -> the review found nothing. Go to 6. Rejected
   candidates cost no fix cycle and no push; that is the point of pass 2.

   **Something CONFIRMED** -> in round 1, fix every CONFIRMED finding. From
   round 2 on, fix only CONFIRMED findings that would block a merge --
   security, correctness, data loss, a broken build or test. A non-blocking
   one (wording, style, a hardening nicety) is not worth another round: note
   it for the final comment and leave the code alone. If nothing blocking is
   left, go to 6. Otherwise run the full test suite and linter, commit with
   conventional messages, push, and return to 1. If a red verdict for this
   head arrived during the round, fix its failures in the same change if you
   have CI-fix attempts left (that counts as one of your two); otherwise report
   `failed` and stop.

6. **Before `ready`, get this head's CI verdict.** If no wait is in flight for
   your current head, and none has returned a verdict for it, arm step 1's job
   now. A wait that comes back empty (the job died, or `TIMEOUT`) is re-armed
   once; after the second empty wait for this head, report `stalled`. Then:

   - **Pending** -> end your turn. Say nothing further and run nothing further.
     There is no blocking wait: in this harness, *waiting means ending your
     turn*. The background job keeps running after you stop, and you are
     re-invoked automatically when it exits. If you find yourself writing "I'll
     wait for the monitor rather than poll" and then running another command,
     you are not waiting -- you are polling, and you will do it forever. Never
     end your turn without a wait in flight for your current head: its
     heartbeats are how octopilot knows an idle worker is alive. On wake, come
     back to this step.
   - **Passed, or `no checks`** -> if you set aside non-blocking findings, post
     **one** PR comment listing them under **Left alone, non-blocking**. Report
     `ready` and stop. That is success, not failure.
   - **Failed** -> fix build and test failures, run the tests and linter,
     commit, push, and step 1 and step 2 bring you back here, with no new round.
     At most **two** CI-fix attempts in the whole loop (a combined push from
     step 5 counts). If it is still red after the second, report `failed` and
     stop -- do not keep pushing at it.

     A check that fails for reasons unrelated to your diff (a broken workflow, a
     flaky external service) is not yours to fix. Say so in your report and stop.

**Stop and report immediately, without claiming another round, if:** a rebase
conflict needs a judgement call, a test fails for a reason you cannot fix
without guessing at intent, or the change needs a decision only a human can
make.

### Reporting

Before every report, stop your CI wait, so that its job cannot beat after the
report: `rm -f "$(git rev-parse --git-dir)/octopilot-ci-wait"`. The job then
exits by itself, and it may wake you with `SUPERSEDED`: after your report, end
your turn without a word or a command.

Every stop ends with exactly one report:

```
$A report "{{KEY}}" <ready|capped|blocked|failed|stalled|held> <sha> "<one line>"
```

It records the report on your item, and the dashboard shows it to the user. The
first line must be that one line -- a human reads it as a summary. Put any
detail on the lines after it, inside the same quotes. Never type into the
octopilot panes: that types over whatever the user is writing there. Never send
desktop notifications (`PushNotification`) either: the dashboard tells the user
when your item needs them.

{{REQUESTS}}

If you are going to be working for more than half an hour without pushing and
without a CI wait in flight, call
`$A heartbeat "{{KEY}}" "<what you are doing>"` so octopilot does not flag you
as stalled. Being reported stalled is harmless; going quiet without
a heartbeat and without a final message is what leaves work stranded.
