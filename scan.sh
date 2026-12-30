#!/usr/bin/env bash
# Thin wrapper: source config, export it, hand off to scan.py.
set -euo pipefail
# A remote herdr-app exec runs without the login profile, so hc (in ~/.local/bin) is not on PATH.
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) PATH="$HOME/.local/bin:$PATH" ;; esac
# Herdr.app opened from the Dock has launchd's PATH, without Homebrew's jq and gh. Last, so it
# never replaces a system tool.
if [ -d /opt/homebrew/bin ]; then PATH="$PATH:/opt/homebrew/bin"; fi
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=config.sh
source "$DIR/config.sh"
export HOME_REPOS ISSUE_ORGS PR_OWNERS REVIEW_CMD REVIEW_LEVEL REVIEW_LEVEL_FOLLOWUP REVIEW_LEVEL_COMMENT MAX_ACTIVE MAX_REVIEW_ROUNDS
export STALE_HOURS REBASE_AUTO REBASE_MAX_CONCURRENT AUTO_REVIEW AUTO_REVIEW_MAX_CONCURRENT ISSUE_MAX_AGE_DAYS STATE_DIR STATE_FILE PROMPT_DIR WIND_DOWN_AT WIND_DOWN_UNTIL
export AGENT_STALL_MIN RE_REVIEW_QUIET_HOURS CLONE_ROOTS CLONE_PREFER
export MODEL_WORK MODEL_INVESTIGATE MODEL_REVIEW_FIX MODEL_REVIEW_COMMENT
export MODEL_REVIEW_FIND MODEL_REVIEW_VERIFY MODEL_PROMPTER MODEL_CODE MODEL_EPIC EPIC_MAX_CHILDREN
export OCTOPILOT_BACKEND DASHBOARD_REFRESH_SECS
export OCTOPILOT_ENGINE WORKER_HOST SETTLE_WORKER_TABS
export OCTOPILOT_CODE_TAB GROUP_DIR GROUP_NAME OCTOPILOT_ORCH_CWD

# A doorbell left in an orchestrator session that is still running: say so, so
# its Monitor stops. The engine drains the inbox now, nothing rings.
if [[ "${1:-}" == "doorbell" ]]; then
  echo "octopilot has no orchestrator any more: stop this Monitor; the engine drains the inbox"
  exit 0
fi

exec python3 "$DIR/scan.py" "$@"
