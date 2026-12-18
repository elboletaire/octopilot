You are reviewing a **stack** of PRs in {{REPO}}. Bottom to top, each one
targets the one below it, and the bottom targets `{{BASE}}`:

    {{STACK}}

(Each entry is `PR:branch`, in merge order.) "the top" below means the top
branch's `origin/` ref. The list can be out of date: a layer may not contain
the head of the one below it, and a new layer may have been opened on top
since the list was written. Step 0 checks both.

{{INSTRUCTIONS}}These PRs belong to someone else. You were asked to review them, nothing more.

**Do not commit. Do not push. Do not rebase. Do not modify any branch.** You
may `git checkout --detach origin/<branch>` to read or run code.

Reviewing one layer in isolation flags things a later layer already fixes. So
the reviews run per PR, in parallel, and nothing is posted until every
candidate has been checked against the merge result (every layer applied) and verified there.

## 0. Set up

`git fetch origin {{BASE}}` and every branch in the stack. Then check for
layers opened on top since the list was written:

```
gh pr list -R {{REPO}} --base <top-branch> --state open --json number,headRefName,author,assignees
```

Exactly one PR, not opened by nor assigned to the user's own account
(`gh api user --jq .login`), and not already tracked by Octopilot (below): it is
a new top layer. Run `git fetch origin <its-branch>`,
add it to the list, bottom to top, and check again with `--base` set to its
branch, until nothing is found. Otherwise stop there: more than one PR on the
same branch is a fork, and a PR of the user's own is not a layer to review
here. Say so in the report, review the layers listed so far, and name every
layer you added in the report.

Octopilot tracks some PRs itself, and works some branches. Check a PR `<n>` on
branch `<its-branch>` against Octopilot's state file, read-only (never write
it):

```
S="${OCTOPILOT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/octopilot}/state.json"
jq -e --arg k '{{REPO}}#<n>' --arg b '<its-branch>' --argjson n <n> '
  (.items | has($k))
  or ([.items | to_entries[] | select((.key | startswith("{{REPO}}#")) and .key != "{{REPO}}#<bottom-PR>") | (.value.stack // [])[].pr] | index($n) != null)
  or ([.items[].branch] | index($b) != null)
  or ((.declined // []) | index($k) != null)' "$S"
```

`<bottom-PR>` is this stack's bottom PR, so its own layers do not count. Exit 0 means Octopilot tracks or declined it: skip that PR, and name it in the
report. Use the same check in `python3` if `jq` is not installed.

Derive each PR's own range: the bottom PR is `origin/<merge-base of {{BASE}} and bottom>..origin/<bottom-branch>`
(`git merge-base origin/{{BASE}} origin/<bottom-branch>`), and every other PR
is `$(git merge-base origin/<branch-below> origin/<its-branch>)..origin/<its-branch>`.
For each layer above the bottom, check `git merge-base --is-ancestor origin/<branch-below> origin/<its-branch>`:
a layer that fails does not contain the head of the one below it. Write the
table of `PR | branch | range | contains the one below` down; every later step
refers to it. The ranges are only the scope of what each review may comment on.

The code is read and tested as it will be **after the whole stack merges into
current `{{BASE}}`**, not at the top branch alone: the bottom may have forked
from a `{{BASE}}` that has since moved, a layer may not contain the one below
it, and changes on both sides that merge cleanly can still break each other.
Build that merge result in a throwaway worktree, merging every layer's head
from the bottom to the top (a head the worktree already contains is a no-op):

```
base=$(git rev-parse origin/{{BASE}})
top=$(git rev-parse origin/<top-branch>)
mwt=$(mktemp -d)/merge
git worktree add --detach "$mwt" "$base"
git -C "$mwt" -c commit.gpgsign=false -c user.name=octopilot \
  -c user.email=octopilot@localhost merge --no-ff --no-edit "$(git rev-parse origin/<bottom-branch>)"
git -C "$mwt" -c commit.gpgsign=false -c user.name=octopilot \
  -c user.email=octopilot@localhost merge --no-ff --no-edit "$(git rev-parse origin/<next-branch>)"
...   one merge for each layer above, up to the top branch
echo "top=$top base=$base mwt=$mwt"
```

If one of these merges conflicts, stop there and follow the merge conflict
section below, not the rest of the merges.

Shell variables do not survive between commands: keep the printed values and
use them literally below.

{{MERGE_CONFLICT}}

For this stack, where that section says `$top` (step 1, "the whole stack
applied"; step 2, a layer's merge-base as the head below), read it as follows.
If every layer contains the one below it (the table), use `$top`. Otherwise
detach `$mwt` at the bottom layer's head and merge each layer head above it
in order, with no `{{BASE}}` in it. If that conflicts too, use `$top` and add
`layers conflict with each other` to the report. Each layer's own range stays
as in the table, not "the head of the layer below".

When the merge is clean, record the base you merged into on the bottom PR's item:
`${OCTOPILOT_DIR:-$HOME/src/octopilot}/scan.sh review-base "{{REPO}}#<bottom-PR>" "$base"`.
`$mwt` is a fresh checkout: install the project's dependencies there before
running tests. When the review is over, `git worktree remove --force "$mwt"`
and `rm -rf "$(dirname "$mwt")"`.

## 1. Pass 1 -- candidates, one subagent per PR, all at once (nothing is posted)

Launch one `Agent` per PR **in a single message**, so they run concurrently,
each with `model: {{FIND_MODEL}}`. Each gets the PR number, its branch, its own
range from the table, the merge-result worktree's path, and this instruction:

> Run `{{REVIEW_CMD}} {{REVIEW_LEVEL}} <PR>` without `--comment`. Restrict
> your findings to that PR's own range; do not judge the other branches. Read
> callers, callees and tests in <$mwt>, the whole stack merged into current
> `{{BASE}}`: a defect can come from the PR meeting code that landed on
> `{{BASE}}` after the stack forked.
> Return a numbered list of candidate findings: file, line, the claimed
> defect, and whether it would block a merge. Do not post anything to GitHub.

Candidates are a wide net and some are false positives. Merge the lists into
one, tagged with the PR each came from. Keep the numbering stable from here on.

## 2. Stack filter -- drop what a later PR already fixes

For every candidate, look at the same code in the merge result `$mwt`, which
has every layer applied:

- If a later PR in the stack changed or removed the lines so that the defect
  no longer exists in `$mwt`, mark it `FIXED-LATER in #N` (the first PR whose
  range touches it) and drop it. Use `git log -S`/`git blame` across the
  ranges when the origin of a change is unclear.
- If two PRs raised the same defect, keep the lowest PR that introduces it and
  drop the duplicate.
- Otherwise it survives, attributed to the PR whose own range introduces the
  defective lines -- which may differ from the PR whose review raised it.

Keep the list of what you dropped and why; it goes in the report, never on
GitHub.

## 3. Pass 2 -- verification in the merge result, in fresh subagents

Launch one `Agent` per PR that still has survivors, **in a single message**,
each with `model: {{VERIFY_MODEL}}`. Give each only the PR number, the
top branch, the merge-result worktree's path and base sha, the range table
and that PR's numbered survivors -- not your reasoning about them, and no
hint of which ones you believe:

> Verify each candidate finding on {{REPO}} PR #<PR> independently, against
> the code as it will be once the whole stack merges into current `{{BASE}}`
> (worktree <$mwt>, `{{BASE}}` at <$base>). For each one, read the code,
> trace the call path, and run the tests or a small repro when that settles
> it. A candidate may be rejected as pre-existing only if the same defect
> exists at <$base> without the stack. Return one verdict per candidate:
> - CONFIRMED -- with the concrete input or state that makes it go wrong,
>   the file:line, and what you ran or read to confirm it;
> - REJECTED -- with the reason it does not hold, including "a later layer of
>   the stack already fixes it" when that is the reason.
> Do not add new findings. Do not post anything to GitHub.

A candidate with no verdict, or a CONFIRMED without concrete evidence, counts
as REJECTED.

## 4. Post -- one review per PR, only what pass 2 confirmed

For each PR in the stack, bottom to top:

1. Read the reviews already on it (`gh pr view <PR> --json reviews,reviewRequests`).
   If the user's account has approved it at its current head, or approved it
   earlier and is not re-requested, post nothing there and say so in the
   report. A PR approved at an earlier commit whose author re-requested the
   user's account gets its one review.
2. Post exactly one GitHub *review*, not a plain comment: "Request changes"
   if at least one CONFIRMED finding attributed to this PR blocks the merge,
   "Approve" otherwise. Put each CONFIRMED finding inline on its line, in the
   PR it is attributed to, with its evidence. A finding goes on exactly one
   PR. GitHub only accepts lines from that PR's diff, so post with
   `commit_id` = that PR's head sha and take line numbers from the file at
   that head, not from the merge worktree.
   - If the merge conflicted, the body opens with the notice from the merge section.
   - If the layer does not contain the head of the one below it, the body
     says so in one line (after the conflict notice, when there is one). That
     line is not a finding and never blocks: the layer is reviewed on its own
     diff, and the report lists it.
   - Never mention candidates, unverified findings, dropped findings, or
     that something "may not hold up". Everything you post was verified.
   - If a post fails, check the PR before retrying, so the same review does
     not go up twice.

Then report the base sha the stack was merged into, the layers added in step 0
(or that none were), any layer that does not contain the one below it, and one
paragraph per PR: the verdict posted (or why nothing), and the counts --
candidates from pass 1, dropped by the stack filter (with the fixing PR for
each), confirmed and rejected in pass 2.

{{HYGIENE}}
