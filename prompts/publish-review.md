The user has read the review you drafted for {{REPO}}, item `{{KEY}}`, and asked for it to go out. Publish it now, as drafted.

**Do not commit. Do not push. Do not rebase. Do not modify any branch.**

The draft, one payload file per PR, drafted at {{DRAFTED_AT}}:

{{DRAFTS}}

Each payload file is the review as it will be posted. Post it as it is: do not edit it.

## 1. Check each head

For each layer, compare its `commit_id` with the PR's head now:

```
gh pr view <pr> -R {{REPO}} --json headRefOid -q .headRefOid
```

**If no drafted layer moved**, go to step 2.

**If any drafted layer moved**, post nothing, not even the layers that did not
move. The user approved the draft for the commits it reviewed, so the draft is
updated and the user publishes it again:

a. Review the new commits of each moved layer, `<commit_id>..<head>`, as the
   review that drafted it did: candidates from a fresh find subagent, verified
   by a fresh verify subagent. Build the merge result as it did:
   `git fetch origin {{BASE}} "pull/<pr>/head"`, a detached worktree of
   `origin/{{BASE}}`, and the new head merged into it. If the merge conflicts,
   review the PR as it stands, as the conflict section of
   `${OCTOPILOT_DIR:-$HOME/src/octopilot}/prompts/shared/merge-conflict-review.md`
   says, and put its notice in the body right after the intro line.
b. Re-check each earlier comment of a moved layer at its new head: take its line
   from `git show <head>:<file>`, drop it when the code it pointed at is fixed,
   and keep it on its new line otherwise.
c. Add each CONFIRMED finding from the new commits, inline, anchored to the new
   head, with its evidence.
d. Rewrite that layer's payload file: `commit_id` = its new head; `event` by the
   draft rule (REQUEST_CHANGES when at least one remaining comment blocks the
   merge, APPROVE otherwise); the body keeps the intro line. A layer with nothing
   left to post is left out of the registration, as the draft prompt does.
e. Register every drafted layer in one call: the moved layers with their
   rewritten files, the unmoved layers with their files as they are. The
   registration replaces the whole draft and deletes the files of any layer it
   does not name, so an omitted layer is dropped. Use the draft prompt's
   `review-draft` command with `--note` naming what moved. When no layer is left,
   register `--none` with a short reason instead.
f. Report as in step 3, with the moved-head line.

## 2. Post, bottom to top

**If every head is unchanged**, post the layers from the bottom of the list to
the top:

a. Skip a layer the user's account has already reviewed at its `commit_id` after
   the drafted time. Any output from this means skip, and the report says so
   (`<your login>` is `gh api user -q .login`):

   ```
   gh api --paginate repos/{{REPO}}/pulls/<pr>/reviews \
     --jq '.[] | select(.user.login == "<your login>" and .commit_id == "<commit_id>" and (.state == "APPROVED" or .state == "CHANGES_REQUESTED") and .submitted_at > "{{DRAFTED_AT}}") | .id'
   ```

b. Otherwise post the payload file as it is:

   ```
   gh api -X POST repos/{{REPO}}/pulls/<pr>/reviews --input <file>
   ```

   If you believe the payload is wrong, do not post it: report `blocked` with
   what is wrong, and stop. After a failed post, check the PR for that review
   before you retry, so the same review does not go up twice.

## 3. Report

When every layer is posted or skipped, report `ready`. The sha is the head of the
item's top PR (its own PR, when it is not a stack):

```
${OCTOPILOT_DIR:-$HOME/src/octopilot}/scan.sh report "{{KEY}}" ready <head> "review posted"
```

Name a skipped layer in the line (`review posted; #<pr> already reviewed`). When
a head moved, report `ready` with `the PR moved: draft updated, nothing posted`
after you register the new draft. When a post was blocked, report `blocked`
with what the user has to do, and stop.
