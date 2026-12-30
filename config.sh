# Octopilot configuration. Sourced by scan.sh, dashboard.sh and the herdr launchers.
# Source it from bash only (it uses bash arrays and ${!name}), never zsh or sh.
#
# Precedence, lowest first: defaults < group < .octopilot.sh < environment (see README).

# Every key set below, so the environment can be put back over them.
_CONFIG_KEYS=(
  HOME_REPOS CLONE_ROOTS CLONE_PREFER ISSUE_ORGS PR_OWNERS REVIEW_CMD
  REVIEW_LEVEL REVIEW_LEVEL_FOLLOWUP REVIEW_LEVEL_COMMENT
  MODEL_WORK MODEL_INVESTIGATE MODEL_REVIEW_FIX MODEL_REVIEW_COMMENT
  MODEL_PROMPTER MODEL_CODE MODEL_EPIC MODEL_REVIEW_FIND MODEL_REVIEW_VERIFY
  MAX_ACTIVE EPIC_MAX_CHILDREN WIND_DOWN_AT WIND_DOWN_UNTIL MAX_REVIEW_ROUNDS AGENT_STALL_MIN RE_REVIEW_QUIET_HOURS
  STALE_HOURS ISSUE_MAX_AGE_DAYS OCTOPILOT_ORCH_CWD DASHBOARD_REFRESH_SECS
  REBASE_AUTO REBASE_MAX_CONCURRENT AUTO_REVIEW AUTO_REVIEW_MAX_CONCURRENT
  OCTOPILOT_BACKEND OCTOPILOT_ENGINE OCTOPILOT_CODE_TAB WORKER_HOST SETTLE_WORKER_TABS
)
_CONFIG_ENV_KEYS=()
_CONFIG_ENV_VALUES=()
# The keys this file decides, not the environment: the dashboard drops them from what it runs,
# so each scan.sh reads the config as it is then.
OCTOPILOT_CONFIG_KEYS=""
for _key in "${_CONFIG_KEYS[@]}"; do
  if [ -n "${!_key+x}" ]; then _CONFIG_ENV_KEYS+=("$_key"); _CONFIG_ENV_VALUES+=("${!_key}")
  else OCTOPILOT_CONFIG_KEYS="$OCTOPILOT_CONFIG_KEYS $_key"; fi
done

# Repos where every open PR is a candidate, whoever wrote it. An entry is a canonical slug (`gh repo view`,
# not a dir name: vocdoni/ui-scaffold redirects to vocdoni/vocdoni-app) or a clone
# folder (`/` or `~`), whose remote gives the slug.
HOME_REPOS="vocdoni/vocdoni-app vocdoni/vocdoni.io vocdoni/vocdoni-integrator-sdk"

# Where your local clones live. Octopilot treats every git repo directly under
# these folders (a real `.git` dir; worktrees are skipped) as "cloned", and
# resolves its GitHub slug and base branch with `gh repo view`. Space-separated.
CLONE_ROOTS="$HOME/src/vocdoni $HOME/src/davinci"

# Two clones can resolve to the same slug (ui-scaffold and vocdoni-app are both
# vocdoni/vocdoni-app). The path listed here wins; otherwise the first in
# alphabetical order does. Worktree sessions are matched to a repo by this path,
# so pick the clone your existing worktrees hang off.
CLONE_PREFER="$HOME/src/vocdoni/ui-scaffold"

# Orgs whose issues are candidates when assigned to you. Add "elboletaire" here
# if you want issue candidates from your personal repos (manga-downloader etc).
ISSUE_ORGS="vocdoni"

# Owners whose PRs are searched (review-requested, assigned, yours). Empty derives
# them from the cloned repos and HOME_REPOS, and nothing derived searches no PRs;
# "*" searches the whole account.
# Each owner costs 3 search requests per tick, and GitHub's search API allows about
# 30 a minute per token, which every group shares.
PR_OWNERS=""

# Slash command for review. `/review` is a verified alias of `/code-review`
# (aliases:["review"] in the 2.1.267 bundle); both work.
REVIEW_CMD="/review"
# review-fix loop, round 1: the one full review of the whole PR. Its pass 1 is the
# largest spend.
REVIEW_LEVEL="high"
# Rounds 2+ review only the diff the loop's own fixes produced since round 1,
# so a narrow pass is cheap. A full re-review every round kept finding new
# nits in its own fixes and always burned the whole MAX_REVIEW_ROUNDS budget.
REVIEW_LEVEL_FOLLOWUP="high"
# Public reviews of someone else's PR: high recall for pass 1 (candidates, never
# posted), then a fresh subagent verifies each one and only CONFIRMED findings
# are posted. Posting pass 1 directly put unverified candidates on GitHub.
REVIEW_LEVEL_COMMENT="high"

# Model pinned per spawned session, by the prompt that CREATES it. Written
# explicitly onto the `claude` command line, so a worker never runs on the user's
# default model -- a prompter on haiku still gets you opus workers. Later prompts (rebase, address-feedback) land in an existing
# session and run on whatever it was spawned with; the model cannot be changed
# without restarting the session, which would destroy its conversation.
#
# A full model id, never a bare alias: an alias resolves to whatever the
# gateway maps it to, and that has started old models. Empty means "do not
# pass --model", i.e. inherit the global default. Append [1m] for 1M context
# (quoted, since [..] is a glob). Standard-context workers were
# auto-compacting mid review loop.
MODEL_WORK='claude-opus-5-6[1m]'               # issue -> implementation, ambiguous spec
MODEL_INVESTIGATE='claude-opus-5-6[1m]'        # open-ended question
MODEL_REVIEW_FIX='claude-opus-5-6[1m]'         # own/assigned PR: rebase, 3 review rounds, CI waits -- the longest-lived session
MODEL_REVIEW_COMMENT='claude-opus-5-6[1m]'     # public review of someone else's PR
# Full model id the launchers pin on the prompter and the code-changes claude, never the global default.
MODEL_PROMPTER='claude-opus-5-6[1m]'
MODEL_CODE='claude-opus-5-6[1m]'
# The epic orchestrator: the session that splits an epic issue into child sessions.
MODEL_EPIC='claude-opus-5-6[1m]'

# Agent-tool aliases for the two review passes (settings.json pins each to a full id).
# Pass 1 wants recall; pass 2 filters its false positives.
MODEL_REVIEW_FIND=opus
MODEL_REVIEW_VERIFY="${MODEL_COLD_REVIEW:-opus}"

# Max agents at work at once: new sessions, reviews, feedback rounds, rebases and
# messages that wake an agent wait their turn above it.
MAX_ACTIVE=6

# Starts only: a queued child of an epic waits while this many of that epic's children hold a
# slot or are starting. A child woken later by feedback is not limited by it.
EPIC_MAX_CHILDREN=3

# Local time (HH:MM) from which the day winds down: every tick reminds you to
# close what is open rather than start anything new, and a "go" asks for
# confirmation before spawning. Empty disables it.
WIND_DOWN_AT="16:00"
# Local time (HH:MM) at which it ends, the next morning when earlier than WIND_DOWN_AT.
# Empty: midnight.
WIND_DOWN_UNTIL="06:00"

# How many self-review rounds octopilot runs on one PR before it stops and
# hands back. Each round is one review-fix pass; the counter increments on
# mark-reviewed, resets when a human leaves a GitHub review (mark-feedback) or
# on `scan.sh reset-rounds <key>`. At the cap the item prints CAPPED and
# octopilot takes no further action on it.
MAX_REVIEW_ROUNDS=5

# An agent-driven item that has neither pushed nor called `heartbeat` for this
# long is reported STALLED. It is a backstop for an agent that died, whose
# background CI wait never returned, or whose final report never arrived --
# silence must not read as work in progress.
AGENT_STALL_MIN=35

# Follow-up reviews of someone else's PR run when the author re-requests the
# review. A push after our review with no re-request stays On hold, and its card says so
# once the branch has been quiet this many hours.
RE_REVIEW_QUIET_HOURS=4

# "on" rebases a fix PR by itself when it conflicts with or falls behind its base. Off: its card
# only says so, and `b` still rebases it by hand.
REBASE_AUTO=on
# At most this many rebases run at once, so a burst of them does not overload the machine.
REBASE_MAX_CONCURRENT=2

# "on" starts a requested review by itself, at the lowest priority: it drafts the review and waits for you to
# publish it (the PUBLISH row). Requested: a PR GitHub lists as review-requested from you, team requests
# included, draft PRs left out. One starts per tick, none while paused or past WIND_DOWN_AT. Off: you start each one with `go`.
AUTO_REVIEW=on
# At most this many auto-started reviews are drafting at once.
AUTO_REVIEW_MAX_CONCURRENT=2

# A session with no PR and no activity for this long is reported STALE.
STALE_HOURS=48

# Issues untouched for longer than this are not proposed. Without it, every
# ancient org issue ever assigned to you shows up as a candidate.
ISSUE_MAX_AGE_DAYS=120

# Folder of the Octopilot space: the herdr plugin and open-gui.sh start its
# panes there. Claude asks once whether to trust it. ~/src holds the clones on
# every workstation.
OCTOPILOT_ORCH_CWD="$HOME/src"

# How often the dashboard re-reads GitHub (through tick, or a read-only snapshot
# in a worktree), in seconds.
# Agent state and octopilot events update instantly; only PR/CI data waits for this.
DASHBOARD_REFRESH_SECS=120

# Backend new sessions spawn on: herdr (the TUI, default) or hc (the herdr-app
# GUI); running sessions keep theirs.
OCTOPILOT_BACKEND="herdr"

# Each tick's action on what it finds: off, plan (logs, changes nothing) or on
# (the engine acts). A checkout other than the live one stays off unless
# OCTOPILOT_STATE_DIR is set.
OCTOPILOT_ENGINE="on"

# Opens the "Octopilot (code changes)" tab in the herdr-app space when 1; 0 leaves it out.
OCTOPILOT_CODE_TAB=0

# Where worker sessions open: a tab of the Octopilot space (GUI) or workspace (TUI)
# (tab), or a space or workspace of their own (space, the old layout). With no
# Octopilot one open, a worker gets its own, with a note. See herdr/README.md.
WORKER_HOST="tab"
# GUI only: settle each new worker tab at spawn (1) -- herdr-app's tab.settle takes
# it out of the lists, still running, until it is opened or its agent needs you --
# or leave it shown (0). The TUI has no settle.
SETTLE_WORKER_TABS=1

# The state dir: OCTOPILOT_STATE_DIR points octopilot at another state (a sandbox,
# a group, a second profile); unset, it is the usual XDG state dir.
STATE_DIR="${OCTOPILOT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/octopilot}"
STATE_FILE="$STATE_DIR/state.json"
PROMPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/prompts"

# A group is a folder of clones with its own state dir (octopilot-groups/<name>/).
# Its `group` record names the folder, and the folder's .octopilot.sh sets the rest.
# group_name_of (group-name.sh) gives its name: OCTOPILOT_NAME, else the folder's basename.
source "$(dirname "${BASH_SOURCE[0]}")/group-name.sh"
GROUP_DIR=""
GROUP_NAME=""
if [[ -f "$STATE_DIR/group" ]]; then
  GROUP_DIR="$(sed -n 's/^folder=//p' "$STATE_DIR/group" | head -n 1)"
fi
if [[ -n "$GROUP_DIR" ]]; then
  GROUP_NAME="$(group_name_of "$GROUP_DIR")" || return 1
  CLONE_ROOTS="$GROUP_DIR"
  OCTOPILOT_ORCH_CWD="$GROUP_DIR"
  # The defaults above are this checkout's own scope: a group starts without it.
  HOME_REPOS=""
  CLONE_PREFER=""
  ISSUE_ORGS=""
  if [[ -f "$GROUP_DIR/.octopilot.sh" ]]; then
    source "$GROUP_DIR/.octopilot.sh" || { echo "config.sh: $GROUP_DIR/.octopilot.sh failed" >&2; return 1; }
  fi
fi

_i=0
while [ "$_i" -lt "${#_CONFIG_ENV_KEYS[@]}" ]; do
  printf -v "${_CONFIG_ENV_KEYS[$_i]}" '%s' "${_CONFIG_ENV_VALUES[$_i]}"
  _i=$((_i + 1))
done
unset _key _i _CONFIG_KEYS _CONFIG_ENV_KEYS _CONFIG_ENV_VALUES
