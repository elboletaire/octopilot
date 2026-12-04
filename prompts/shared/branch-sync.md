**Sync `{{BRANCH}}` with GitHub before anything else.** The worktree may start from an
old local copy of the branch that has drifted from the PR. Before you change, rebase or
push anything:

```
git fetch origin {{BRANCH}}
git rev-list --left-right --count HEAD...origin/{{BRANCH}}
```

- `0 0`: in sync.
- `0 N`, only GitHub is ahead: `git merge --ff-only origin/{{BRANCH}}`.
- `N 0` or `N M`, local commits GitHub doesn't have (`git log --oneline
  origin/{{BRANCH}}..HEAD`). If you made them in this session, keep them, rebased onto
  `origin/{{BRANCH}}` when GitHub moved too. Otherwise they are an old local copy and the PR
  on GitHub is the truth: stop, push nothing, and report `blocked` with both logs.

Note `git rev-parse origin/{{BRANCH}}`: it is the head you start from. A force push always
names the head you last saw on GitHub, `git push --force-with-lease={{BRANCH}}:<that sha>`,
so it can never overwrite commits you did not see. Never `git push --force`, and never a
bare `--force-with-lease` after a fetch: the fetch makes it check nothing.
