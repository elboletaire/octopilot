#!/usr/bin/env bash
# The GUI twin of open.sh: the Octopilot space in herdr-app, with two tabs by default
# (a third, engine, with --show-engine):
#   OCTOPILOT: the octopilot-kitchen mod on the left, over the octopilot-chat mod (the
#     kitchen KITCHEN_PX tall); on the right the octopilot-dashboard mod, full height
#   Octopilot (code changes): the code agent's own claude (a terminal, never parked), only
#     with OCTOPILOT_CODE_TAB=1 (off by default)
#   engine: the headless dashboard (the engine's host, dashboard.sh --headless) and the
#     prompter, as hc terminals started with no herdr.space label, so hidden from birth
#     (no window needed). --show-engine shows them (a window step); a rerun without it
#     parks any shown by an earlier run. An agent of an earlier launcher is retired here.
# Each claude is labelled octopilot.agent=<name> and octopilot.session=<uuid>
# (its transcript, read by scan.py speech and chat). --terminals builds the
# TUI-style layout instead (the curses dashboard is the host, the prompter on its left),
# and needs the window.
# Only the window steps (the mod panes, names, focus, shows and parks) need herdr-app: without
# a window each is skipped with a log line, and the space and its terminals still come from
# herdr-core. The skipped steps are left in $STATE_DIR/layout-pending for a run with a window.
# --no-layout is accepted and does nothing (there is no octopilot layout any more).
# --close-launcher closes this terminal's own pane at the end (the tab goes with its last
# pane; without a window the terminal is ended), for the key or the palette (programs.json).
# A failed run keeps that pane open (the error, the log, Enter). From a worktree it needs
# OCTOPILOT_STATE_DIR (see herdr/README.md).
# The first argument is the group's folder; its name (group-name.sh) names the group, and its state
# dir is octopilot-groups/<name> (one Octopilot per folder). Without it, a terminal gets a picker of
# the known groups; without one, the usage and the groups are printed and the run exits 2.
set -euo pipefail
# A remote herdr-app exec runs without the login profile, so hc (in ~/.local/bin) is not on PATH.
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) PATH="$HOME/.local/bin:$PATH" ;; esac
# Herdr.app opened from the Dock has launchd's PATH, without Homebrew's jq and gh. Last, so it
# never replaces a system tool.
if [ -d /opt/homebrew/bin ]; then PATH="$PATH:/opt/homebrew/bin"; fi
APP="herdr-app"
HC="hc"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
# The live checkout, as settings.json loads it (scan.py installed_dir). OCTOPILOT_DIR is
# the running checkout, so a worktree's would be wrong here.
LIVE_DIR="$("$DIR/scan.sh" installed-dir 2>/dev/null || true)"
LIVE_DIR="${LIVE_DIR:-$(cd "$HOME/src/octopilot" 2>/dev/null && pwd -P || echo "$HOME/src/octopilot")}"
LABEL="Octopilot"                      # "Octopilot <group>" once the group is known
ORCH_AGENT="octopilot"                 # the label of a retired agent: the migration only
PROMPTER_AGENT="octopilot-prompter"    # scan.py's PROMPTER_AGENT
HEADLESS_AGENT="octopilot-headless"    # scan.py's HEADLESS_AGENT: the engine's host
CODE_AGENT="octopilot-code"            # scan.py's CODE_AGENT
# The roles of the mod panes. Each pane is named role-<hash of the checkout's dir> (pane_name),
# and its mod finds it in panes() by the name given in props.pane_name.
DASHBOARD_PANE="octopilot-dashboard"
PROMPTER_PANE="octopilot-prompter"
KITCHEN_PANE="octopilot-kitchen"
KITCHEN_PX=300                         # the kitchen's height above the chat
MAIN_TAB="OCTOPILOT"
ENGINE_TAB="engine"
CODE_TAB="Octopilot (code changes)"
CODE_CWD="$DIR"                        # the octopilot dir: its AGENTS.md is the code agent's guide
# shellcheck source=../group-name.sh
source "$DIR/group-name.sh"

real_path() {
  python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}
lock_fd() {
  python3 -c '
import fcntl, sys, time
fd, wait = int(sys.argv[1]), float(sys.argv[2])
end = time.time() + wait
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if time.time() >= end:
            sys.exit(1)
        time.sleep(0.2)
' "$1" "$2"
}

TERMINALS=0
CLOSE_LAUNCHER=0
HIDE_ENGINE=1
FOLDER_ARG=""
# The terminals this run has ended, space-separated and padded: find_agent never adopts them.
ENDED=" "
LOG=""
TEE_PID=""
# The terminal's stdout and stderr, kept on fds 3 and 4 while the log tee runs.
exec 3>&1 4>&2
# Puts stdout and stderr back on the terminal, then ends the log tee once it has drained the
# pipe. The 5 s cap is for a daemon that inherited the pipe: on_exit closes the saved fds
# that bash keeps for a failing function run with a redirection (fd 10 and up).
flush_log() {
  exec 1>&3 2>&4
  if [ -n "$TEE_PID" ]; then
    for _ in $(seq 50); do kill -0 "$TEE_PID" 2>/dev/null || break; sleep 0.1; done
    kill "$TEE_PID" 2>/dev/null || true
    wait "$TEE_PID" 2>/dev/null || true
    TEE_PID=""
  fi
}
# Runs at every exit, set -e failures included. A failed run from the launcher keeps its
# pane, so the error, the log and Enter stay readable until Enter closes it.
on_exit() {
  local status=$?
  trap - EXIT
  exec 10>&- 11>&- 12>&- || true
  # The engine's locks go before the Enter wait below: a failed pane must not freeze the engine.
  exec 8>&- 9>&- || true
  if [ "$status" -ne 0 ] && [ "$CLOSE_LAUNCHER" = 1 ]; then
    if [ -n "$LOG" ]; then echo "open-gui.sh: failed (status $status); the log is $LOG" >&2; fi
    flush_log
    printf 'Press Enter to close this pane. ' >&4
    if [ -t 0 ]; then read -r _ || true; fi
  fi
  flush_log
  exit "$status"
}
trap on_exit EXIT
trap 'echo "open-gui.sh: line $LINENO: $BASH_COMMAND failed" >&2' ERR
# A failed layout read in a $(...) subshell signals this shell (refresh_layout): the run ends here.
trap 'exit 1' USR1
usage() {
  echo "usage: open-gui.sh [<group folder>] [--terminals] [--show-engine] [--hide-engine] [--no-layout] [--close-launcher]"
}
for arg in "$@"; do
  case "$arg" in
    --terminals) TERMINALS=1 ;;
    --close-launcher) CLOSE_LAUNCHER=1 ;;
    --no-layout) ;;
    --hide-engine) HIDE_ENGINE=1 ;;
    --show-engine) HIDE_ENGINE=0 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "open-gui.sh: unknown argument $arg" >&2; exit 2 ;;
    *)
      if [ -n "$FOLDER_ARG" ]; then echo "open-gui.sh: unknown argument $arg (the group is $FOLDER_ARG)" >&2; exit 2; fi
      if [ -z "$arg" ]; then echo "open-gui.sh: the group folder is empty" >&2; exit 2; fi
      FOLDER_ARG=${arg/#\~/$HOME} ;;
  esac
done

# The groups: octopilot-groups/<name>, each holding a group file (folder=<realpath>). The legacy
# state dir may be symlinked there (a migration): states are compared by realpath.
GROUPS_ROOT="${XDG_STATE_HOME:-$HOME/.local/state}/octopilot-groups"
LEGACY_STATE="${XDG_STATE_HOME:-$HOME/.local/state}/octopilot"

# A checkout other than the live one runs on a scratch state only. The live states (the legacy dir
# and octopilot-groups/*, by realpath, so a symlink to one counts) are refused even when
# OCTOPILOT_STATE_DIR names them: a claude of the code-changes tab has it set.
if [ "$DIR" != "$LIVE_DIR" ]; then
  if [ -z "${OCTOPILOT_STATE_DIR:-}" ]; then
    echo "open-gui.sh: $DIR is not the live octopilot ($LIVE_DIR), and would" \
      "share its state.json. Set OCTOPILOT_STATE_DIR to a scratch state dir outside $LEGACY_STATE" \
      "and $GROUPS_ROOT/." >&2
    exit 1
  fi
  state_real=$(real_path "$OCTOPILOT_STATE_DIR")
  if [ "$state_real" = "$(real_path "$LEGACY_STATE")" ] || \
    [[ "$state_real" == "$(real_path "$GROUPS_ROOT")"/* ]]; then
    echo "open-gui.sh: $DIR is not the live octopilot ($LIVE_DIR), and OCTOPILOT_STATE_DIR" \
      "($OCTOPILOT_STATE_DIR) is a live state. Set OCTOPILOT_STATE_DIR to a scratch state dir" \
      "outside $LEGACY_STATE and $GROUPS_ROOT/." >&2
    exit 1
  fi
fi

# The folder a group state dir records (its group file), if any.
group_folder_of() {
  if [ ! -f "$1/group" ]; then return 0; fi
  sed -n 's/^folder=//p' "$1/group" | head -n1
}

# Records the folder of a group state dir (its group file), creating the dir.
write_group_record() {
  mkdir -p "$1"
  printf 'folder=%s\n' "$2" >|"$1/group"
}

# True when the legacy state dir holds an Octopilot state that is no group yet: a state.json and no
# group record. adopt-legacy-state (scan.sh) makes it one.
legacy_unmigrated() {
  [ -f "$LEGACY_STATE/state.json" ] && [ -z "$(group_folder_of "$LEGACY_STATE")" ]
}

# Says what to do with an unmigrated legacy state, when there is one.
legacy_hint() {
  if ! legacy_unmigrated; then return 0; fi
  echo "open-gui.sh: the existing Octopilot state in $LEGACY_STATE isn't a group yet. Write" \
    "<its folder>/.octopilot.sh, then run scan.sh adopt-legacy-state <its folder> (see README.md)" >&2
}

# The known groups, most recently opened first, as "<stamp>\t<name>\t<folder>" lines (the stamp
# is the last-open file's mtime, else the group file's).
known_groups() {
  local g dir stamp
  for g in "$GROUPS_ROOT"/*/group; do
    if [ ! -f "$g" ]; then continue; fi
    dir=$(dirname "$g")
    stamp=$(date -r "$dir/last-open" +%s 2>/dev/null || date -r "$g" +%s)
    printf '%s\t%s\t%s\n' "$stamp" "$(basename "$dir")" "$(group_folder_of "$dir")"
  done | sort -rn
}

# Lists the known groups and reads a choice on the terminal: a number, or the last option, a
# folder typed in. Sets FOLDER.
choose_folder() {
  local -a names=() folders=()
  local stamp name folder n i choice
  while IFS=$'\t' read -r stamp name folder; do
    names+=("$name")
    folders+=("$folder")
  done < <(known_groups)
  n=${#names[@]}
  for ((i = 0; i < n; i++)); do printf '  %d) %s  (%s)\n' $((i + 1)) "${names[i]}" "${folders[i]}" >&2; done
  printf '  %d) a folder\n' $((n + 1)) >&2
  printf 'Group [1]: ' >&2
  if ! read -r choice; then echo "open-gui.sh: no group chosen" >&2; exit 2; fi
  choice=${choice:-1}
  case "$choice" in
    ''|*[!0-9]*) echo "open-gui.sh: $choice is not a choice" >&2; exit 2 ;;
  esac
  if [ "$choice" -ge 1 ] && [ "$choice" -le "$n" ]; then
    FOLDER=${folders[choice - 1]}
  elif [ "$choice" = $((n + 1)) ]; then
    printf 'Folder: ' >&2
    if ! read -r FOLDER; then echo "open-gui.sh: no folder given" >&2; exit 2; fi
    FOLDER=${FOLDER/#\~/$HOME}
    if [ -z "$FOLDER" ]; then echo "open-gui.sh: the group folder is empty" >&2; exit 2; fi
  else
    echo "open-gui.sh: $choice is not a choice" >&2
    exit 2
  fi
}

# The group: its folder (the argument, else a picker on a terminal), named by group_name_of.
# OCTOPILOT_STATE_DIR (a scratch state, or the group a launcher terminal inherited) names the state dir itself, and a
# folder given with it is recorded there when the dir has none.
FOLDER=""
if [ -n "$FOLDER_ARG" ]; then
  FOLDER=$FOLDER_ARG
elif [ -z "${OCTOPILOT_STATE_DIR:-}" ]; then
  if [ ! -t 0 ]; then
    usage >&2
    echo "known groups:" >&2
    known_groups | while IFS=$'\t' read -r _ name folder; do echo "  $name  ($folder)" >&2; done
    legacy_hint
    exit 2
  fi
  legacy_hint
  choose_folder
fi
if [ -n "$FOLDER" ]; then
  if [ ! -d "$FOLDER" ]; then echo "open-gui.sh: $FOLDER is not a folder" >&2; exit 2; fi
  FOLDER=$(cd "$FOLDER" && pwd -P)
fi
GROUP=""
if [ -n "$FOLDER" ]; then GROUP=$(group_name_of "$FOLDER") || exit 2; fi
if [ -n "${OCTOPILOT_STATE_DIR:-}" ]; then
  STATE_DIR=$OCTOPILOT_STATE_DIR
  recorded=$(group_folder_of "$STATE_DIR")
  if [ -n "$recorded" ] && [ -n "$FOLDER" ] && [ "$recorded" != "$FOLDER" ]; then
    echo "open-gui.sh: OCTOPILOT_STATE_DIR ($STATE_DIR) is the state of $recorded, not $FOLDER;" \
      "point it at another dir, or unset it to use octopilot-groups/$GROUP" >&2
    exit 1
  fi
  if [ -z "$recorded" ] && [ -n "$FOLDER" ]; then write_group_record "$STATE_DIR" "$FOLDER"; fi
  if [ -n "$recorded" ] && [ -z "$GROUP" ]; then GROUP=$(group_name_of "$recorded") || exit 2; fi
else
  STATE_DIR="$GROUPS_ROOT/$GROUP"
  recorded=$(group_folder_of "$STATE_DIR")
  if [ -n "$recorded" ] && [ "$recorded" != "$FOLDER" ]; then
    echo "open-gui.sh: the group $GROUP is $recorded (octopilot-groups/$GROUP), not $FOLDER;" \
      "set OCTOPILOT_NAME in $FOLDER/.octopilot.sh to name it another way, or OCTOPILOT_STATE_DIR" \
      "to a state dir of your own for $FOLDER" >&2
    exit 1
  fi
  # A folder whose OCTOPILOT_NAME changed would get a second state dir and leave the first orphaned.
  for g in "$GROUPS_ROOT"/*/group; do
    [ -f "$g" ] || continue
    other=$(basename "$(dirname "$g")")
    if [ "$other" != "$GROUP" ] && [ "$(group_folder_of "$(dirname "$g")")" = "$FOLDER" ]; then
      echo "open-gui.sh: $FOLDER is the group $other (octopilot-groups/$other), and its OCTOPILOT_NAME" \
        "now names it $GROUP. To rename it, close Octopilot and move octopilot-groups/$other to" \
        "octopilot-groups/$GROUP, then re-run herdr-app/install.sh and remove the octopilot-$other" \
        "entry from programs.json by hand; or set OCTOPILOT_NAME back to $other" >&2
      exit 1
    fi
  done
  if [ -z "$recorded" ] && [ ! -e "$STATE_DIR" ] && legacy_unmigrated; then
    # A new group here would sit beside the legacy state and leave it behind.
    echo "open-gui.sh: the existing Octopilot state in $LEGACY_STATE isn't a group yet, so $GROUP" \
      "is not created beside it. Write $FOLDER/.octopilot.sh, then run scan.sh adopt-legacy-state $FOLDER" \
      "first (see README.md)" >&2
    exit 2
  fi
  if [ -z "$recorded" ]; then write_group_record "$STATE_DIR" "$FOLDER"; fi
fi

# The scope knobs and the engine mode the caller set, read before config.sh
# supplies its defaults: only these are forwarded, so the defaults keep applying.
declare -a scope=()
for v in HOME_REPOS ISSUE_ORGS PR_OWNERS CLONE_ROOTS OCTOPILOT_ENGINE WORKER_HOST SETTLE_WORKER_TABS; do
  if [ -n "${!v:-}" ]; then scope+=("$v=${!v}"); fi
done

set -a
# The group's state dir, which config.sh takes as its STATE_DIR.
OCTOPILOT_STATE_DIR=$STATE_DIR
# shellcheck source=../config.sh
source "$DIR/config.sh"
set +a
LABEL="Octopilot${GROUP:+ $GROUP}"
OCTOPILOT_CODE_TAB="${OCTOPILOT_CODE_TAB:-0}"
# The state dir compared by realpath (is_mine, the dashboard's props).
STATE_REAL=$(real_path "$STATE_DIR")
# The window steps a run without a window skipped, for a later run with one (see record_layout).
PENDING_FILE="$STATE_DIR/layout-pending"

# Everything this run prints goes to the log too: the last run, and the one before as .1.
LOG="$STATE_DIR/open-gui.log"
mkdir -p "$STATE_DIR"
touch "$STATE_DIR/last-open"
if [ -e "$LOG" ]; then mv -f "$LOG" "$LOG.1"; fi
# The tee ignores HUP: a pane closed while the script runs still writes the whole log.
exec > >(trap '' HUP; exec tee "$LOG") 2>&1
TEE_PID=$!

# The engine's locks, held for the whole run, in the order the engine takes them (tick, then
# exec): a tick or a drain finds them held and says so, so it acts on nothing while workers
# are restored. Released when this process exits.
exec 8>"$STATE_DIR/tick.lock"
if ! lock_fd 8 0; then
  echo "open-gui.sh: waiting for the engine's tick to finish" >&2
  if ! lock_fd 8 600; then
    echo "open-gui.sh: $STATE_DIR/tick.lock is still held after 600 s; a tick is running" >&2
    exit 1
  fi
fi
exec 9>"$STATE_DIR/exec.lock"
if ! lock_fd 9 0; then
  echo "open-gui.sh: waiting for the engine's drain to finish" >&2
  if ! lock_fd 9 600; then
    echo "open-gui.sh: $STATE_DIR/exec.lock is still held after 600 s; a drain is running" >&2
    exit 1
  fi
fi
# The children do not inherit the locks: a herdr-app or hc that outlived this run would
# otherwise keep the engine locked.
herdr-app() { command herdr-app "$@" 8>&- 9>&-; }
hc() { command hc "$@" 8>&- 9>&-; }

# Every session and pane started here gets the hc backend, this octopilot's
# directory (the skills' scan.sh, see OCTOPILOT_DIR in plugin/skills), and the
# state dir and scope knobs a test sets.
envs=(OCTOPILOT_BACKEND=hc "OCTOPILOT_DIR=$DIR" "OCTOPILOT_STATE_DIR=$STATE_DIR")
envs+=("${scope[@]+"${scope[@]}"}")

# The name of a mod pane: its role and a short hash of this checkout's dir and state dir, so two
# checkouts, or two groups of one checkout, in one window each find their own.
DIR_HASH=$(printf '%s\n%s' "$DIR" "$STATE_REAL" | sha1sum | cut -c1-8)
pane_name() {
  printf '%s-%s' "$1" "$DIR_HASH"
}

# The props of the mods, which read their octopilot from them.
MOD_PROPS="$(jq -nc --arg dir "$DIR" --arg state "$STATE_DIR" '{dir: $dir, state_dir: $state}')"
DASH_PROPS="$(jq -nc --argjson mod "$MOD_PROPS" --arg name "$(pane_name "$DASHBOARD_PANE")" \
  '$mod + {pane_name: $name}')"
PROMPTER_PROPS="$(jq -nc --argjson mod "$MOD_PROPS" --arg name "$(pane_name "$PROMPTER_PANE")" \
  '$mod + {pane_name: $name}')"
# The kitchen's pane is named by pane.rename to the same name, which its mod finds by pane_name.
KITCHEN_PROPS="$(jq -nc --argjson mod "$MOD_PROPS" --arg name "$(pane_name "$KITCHEN_PANE")" \
  '$mod + {pane_name: $name}')"

# `herdr-app ...` with its output on stdout; a failure stops here with the
# output it printed, so a refused command says why.
app() {
  local out
  if ! out=$("$APP" "$@" 2>&1); then
    echo "open-gui.sh: $APP $* failed: $out" >&2
    exit 1
  fi
  printf '%s\n' "$out"
}

# Like app, but retried for 15 s while herdr-app answers "no tab" or "no running terminal": it
# lists a tab or terminal the core has just made a moment later. Returns 1 with the output once
# the tries are used up; the caller says what was not done.
app_listed() {
  local i out
  for i in $(seq 30); do
    if out=$("$APP" "$@" 2>&1); then
      printf '%s\n' "$out"
      return 0
    fi
    case "$out" in
      *"no tab "*|*"no running terminal"*) sleep 0.5 ;;
      *) break ;;
    esac
  done
  printf '%s\n' "$out"
  return 1
}

# herdr-app's status, from its exit code: 0 when the window answers. Anything else means no
# window here: 2 (no socket, or a stale one that refuses), or it did not answer in time. No
# window is ever started: two windows over one machine's layout would fight over it.
window_status() {
  local rc=0
  timeout 5 "$APP" status >/dev/null 2>&1 8>&- 9>&- || rc=$?
  return "$rc"
}

# What the window check found, for a message that needs a window.
no_window_note() {
  if [ "$WINDOW_RC" = 2 ]; then echo "herdr-app has no window on $(uname -n)"; else
    echo "herdr-app did not answer on $(uname -n) (status $WINDOW_RC)"; fi
}

# Runs a window step (mod panes, names, focus, shows, parks; $1 is its key for layout-pending,
# $2 says what it does): without a window it is skipped, with a log line, and its key is kept.
SKIPPED_STEPS=()
window_only() {
  local step=$1 what=$2
  shift 2
  if [ "$HAVE_WINDOW" = 1 ]; then "$@"; return 0; fi
  echo "open-gui.sh: no herdr-app window on $(uname -n); skipped $what" >&2
  SKIPPED_STEPS+=("$step")
}

# herdr-app's spaces and tabs in the shape `herdr-app ls` gives ({spaces: [...]}), from
# herdr-core (scan.sh core-layout, no window needed). refresh_layout is the only read; the
# readers use LAYOUT as it was last read. A failed read ends the run: a subshell signals the main
# shell (USR1, trapped there as exit 1), so no read inside $(...) can end as an empty layout.
# core-layout prints null when the core does not answer.
LAYOUT=""
refresh_layout() {
  local out
  # Without a window the labels-only spaces count too: the core's document alone does not list them.
  local -a pending=()
  if [ "$HAVE_WINDOW" = 0 ]; then pending=(--pending); fi
  if out=$(env "${envs[@]}" "$DIR/scan.sh" core-layout ${pending[@]+"${pending[@]}"}) \
    && jq -e 'type == "array"' <<<"$out" >/dev/null; then
    LAYOUT=$(jq -nc --argjson s "$out" '{spaces: $s}')
    return 0
  fi
  echo "open-gui.sh: herdr-core on $(uname -n) does not answer (scan.sh core-layout)" >&2
  # In a subshell $$ is the main shell's pid; the main shell returns 1 itself.
  # bash 3.2 leaves BASH_SUBSHELL at 0 inside <(...), so never call this from one.
  if [ "$BASH_SUBSHELL" -gt 0 ]; then kill -USR1 $$; fi
  return 1
}

# The layout last read by refresh_layout, in herdr-app ls's shape. Pure: it never reads herdr-core.
app_ls() {
  printf '%s\n' "$LAYOUT"
}

# A JSON argv array from its arguments, as herdr-app takes it.
argv_json() {
  jq -nc '$ARGS.positional' --args -- "$@"
}

# The user's login shell (the gateway env of ~/.zshrc.local runs in it).
login_shell() {
  local sh="${SHELL:-}"
  if [ -z "$sh" ]; then sh=$(python3 -c 'import os, pwd; print(pwd.getpwuid(os.getuid()).pw_shell)'); fi
  echo "$sh"
}

# A JSON argv run in the user's interactive shell. pane.split runs its argv as given; exec ends
# the terminal with its program.
shell_argv() {
  jq -nc --arg sh "$(login_shell)" --argjson argv "$1" '[$sh, "-ic", "exec \"$@\"", $sh] + $argv'
}

# Starts argv (JSON, unwrapped) through hc, with no window, in the login shell as scan.py's
# hc_start does. keep 1 (--keep) leaves a shell once argv exits; $3 is the folder, the rest are
# labels (k=v). Prints its address.
hc_start() {
  local argv=$1 keep=$2 cwd=$3 body out address label arg
  local -a flags=() wrapped=()
  shift 3
  body='exec "$@"'
  if [ "$keep" = 1 ]; then body='"$@"; exec "$0" -i'; flags+=(--keep); fi
  for label in "$@"; do flags+=(--label "$label"); done
  while IFS= read -r -d '' arg; do wrapped+=("$arg"); done < <(jq -nj --arg sh "$(login_shell)" --arg body "$body" --argjson argv "$argv" \
    '([$sh, "-ic", $body, $sh] + $argv)[] + "\u0000"')
  if ! out=$("$HC" run --bg --json --no-parent --cwd "$cwd" ${flags[@]+"${flags[@]}"} -- ${wrapped[@]+"${wrapped[@]}"}); then
    echo "open-gui.sh: hc run failed: $out" >&2
    return 1
  fi
  address=$(jq -r '.address // empty' <<<"$out")
  if [ -z "$address" ]; then
    echo "open-gui.sh: hc run gave no address: $out" >&2
    return 1
  fi
  echo "$address"
}

# Prints the program in the foreground of terminal $1. macOS herdr-core names claude by its
# version (2.1.354), so its argv[0] says claude.
foreground_of() {
  "$HC" get "$1" --json | jq -r '
    if .foreground.name == "claude" or ((.foreground.argv[0] // "") | split("/") | .[-1]) == "claude"
    then "claude" else (.foreground.name // empty) end'
}

# True when a terminal runs a shell in the foreground: a bare one, as reap_dead counts them.
is_bare_shell() {
  local fg
  fg=$(foreground_of "$1") || return 1
  case "$fg" in zsh|bash|sh|fish) return 0 ;; esac
  return 1
}

# True when terminal $1 is a bare shell this checkout's code agent left, and not the terminal this
# launcher runs in: the only shell add_code_tab may end.
is_code_shell() {
  [ "$1" != "${HC_TERMINAL_ID:-}" ] && is_mine "$1" \
    && [ "$(label_of "$1" octopilot.agent)" = "$CODE_AGENT" ] && is_bare_shell "$1"
}

# Waits (up to 15 s) until terminal $1 runs its program, not a shell: a new terminal starts in one.
await_program() {
  local i
  for i in $(seq 30); do
    if ! is_bare_shell "$1"; then return 0; fi
    sleep 0.5
  done
  return 1
}

# The argv of the headless dashboard, the engine's host (run through the shell by herdr-app).
headless_argv() {
  argv_json env "${envs[@]}" bash "$DIR/dashboard.sh" --headless
}

# The host of a space built without a window: a headless in a tab of its own, labelled with the
# space, so herdr-core lists the space while it runs. octopilot.space keeps the space once a window
# parks the host (park_engine). Prints its address.
start_space_host() {
  local tab
  tab=$(new_tab_id)
  hc_start "$(headless_argv)" 0 "$OCTOPILOT_ORCH_CWD" "herdr.space=$1" "herdr.tab=$tab" \
    "octopilot.space=$1" "octopilot.agent=$HEADLESS_AGENT" "octopilot.dir=$DIR" "octopilot.state=$STATE_DIR"
}

# A new space id for a space built without a window (herdr-app would name its own).
new_space_id() {
  echo "sp$(uuidgen | tr -d '-' | tr '[:upper:]' '[:lower:]')"
}

# A new tab id for a tab that is started through hc (herdr.tab), as new_space_id does for a space.
new_tab_id() {
  echo "tb$(uuidgen | tr -d '-' | tr '[:upper:]' '[:lower:]')"
}

# True when space $1 is a labels-only space (herdr-core lists it, no window has adopted it).
space_pending() {
  app_ls | jq -e --arg s "$1" '.spaces[] | select(.id == $s and .pending == true)' >/dev/null
}

# A fresh session id for a claude that is started with --session-id.
new_session() {
  uuidgen | tr '[:upper:]' '[:lower:]'
}

# The --settings that put a worktree's octopilot plugin in place of the
# installed one (empty on the live checkout), for every claude started here.
SETTINGS="$(OCTOPILOT_DIR="$DIR" "$DIR/scan.sh" plugin-settings)"

# argv for a claude session: its session id (empty: none), an optional prompt, a folder (empty:
# the pane's own, `env -C` otherwise) and a model (empty: the default). A 5th argument "resume"
# resumes session $1 (--resume, no prompt: the skill is already in the conversation).
session_argv() {
  local args=(env)
  if [ -n "${3:-}" ]; then args+=(-C "$3"); fi
  args+=("${envs[@]}" claude)
  if [ -n "$SETTINGS" ]; then args+=(--settings "$SETTINGS"); fi
  if [ -n "${4:-}" ]; then args+=(--model "$4"); fi
  if [ "${5:-}" = resume ]; then
    args+=(--resume "$1")
  elif [ -n "${1:-}" ]; then
    args+=(--session-id "$1")
  fi
  if [ -n "${2:-}" ]; then args+=("$2"); fi
  argv_json "${args[@]}"
}

# "<session>\t<cwd>" of a launcher's claude as its last run recorded it, when its transcript
# exists and its folder still does (scan.sh launcher-session); nothing otherwise: a fresh start.
recorded_session() {
  local out
  out=$(env "${envs[@]}" "$DIR/scan.sh" launcher-session "$1" 2>/dev/null) || out=""
  if [ -z "$out" ]; then return 0; fi
  if [ ! -d "${out#*$'\t'}" ]; then
    echo "open-gui.sh: the $1 claude's folder ${out#*$'\t'} is gone; it starts fresh" >&2
    return 0
  fi
  echo "$out"
}

# True when the terminal is labelled as run from this checkout and this state dir. An unlabelled
# one is never ours: only labelled terminals are ever killed or reused. A terminal of an earlier
# launcher has no octopilot.state label: it is the legacy state dir's.
is_mine() {
  local d s
  d=$("$HC" get "$1" --json | jq -r '.labels["octopilot.dir"] // empty')
  [ -n "$d" ] && [ "$(real_path "$d")" = "$DIR" ] || return 1
  s=$(label_of "$1" octopilot.state)
  if [ -z "$s" ]; then s=$LEGACY_STATE; fi
  [ "$(real_path "$s")" = "$STATE_REAL" ]
}

# Labels a mine terminal that an earlier launcher left without octopilot.state with this state dir.
adopt_state() {
  if [ -z "$(label_of "$1" octopilot.state)" ]; then
    "$HC" label "$1" "octopilot.state=$STATE_DIR" >/dev/null || true
  fi
}

# The address of this checkout's terminal labelled as an octopilot agent, if any, a bare
# shell (a restored one after a reboot) included: it still proves the space. Pure lookup.
find_labelled() {
  local t
  for t in $("$HC" ls --json --label "octopilot.agent=$1" | jq -r '.terminals[].address'); do
    case "$ENDED" in *" $t "*) continue ;; esac
    if is_mine "$t"; then adopt_state "$t"; echo "$t"; return 0; fi
  done
}

# The address of this checkout's terminal labelled as an octopilot agent that runs
# (a labelled bare shell is not the agent, see find_labelled). Pure lookup: it never kills
# (see reap_dead). The launcher holds the engine's locks, so no shell here is starting.
find_agent() {
  local t fg
  for t in $("$HC" ls --json --label "octopilot.agent=$1" | jq -r '.terminals[].address'); do
    case "$ENDED" in *" $t "*) continue ;; esac
    if ! is_mine "$t"; then continue; fi
    fg=$(foreground_of "$t")
    case "$fg" in zsh|bash|sh|fish) continue ;; esac
    adopt_state "$t"
    echo "$t"
    return 0
  done
}

# The engine's host is this checkout's headless dashboard: the terminal the chat, the
# kitchen and the space are recorded on. An unlabelled one is never adopted.
find_host() { find_agent "$HEADLESS_AGENT"; }

# The headless's address, waiting up to 15 s for find_host to see it: a terminal this run has just
# started may still be in its shell, which find_agent does not count (herdr-app runs an argv in one).
# Prints nothing when it never shows.
await_host() {
  local i host
  for i in $(seq 30); do
    host=$(find_host)
    if [ -n "$host" ]; then
      echo "$host"
      return 0
    fi
    sleep 0.5
  done
  return 1
}

# The value of a label of a terminal, if it has it.
label_of() {
  "$HC" get "$1" --json | jq -r --arg k "$2" '.labels[$k] // empty'
}

# Ends a terminal of this checkout: kill, wait (bounded) until herdr lists it live no
# more, then rm. Remembered as ended, so find_agent never adopts it while it dies.
end_terminal() {
  local i
  "$HC" kill "$1" >/dev/null || true
  for i in $(seq 10); do
    "$HC" ls --json | jq -e --arg t "$1" '.terminals[] | select(.address == $t)' >/dev/null || break
    sleep 0.5
  done
  "$HC" rm "$1" >/dev/null || true
  ENDED="$ENDED$1 "
}

# True when terminal $1 is in the code-changes tab of its space.
in_code_tab() {
  local tab
  tab=$(locate "$1" | cut -f2)
  [ -n "$tab" ] && [ "$(app_ls | jq -r --arg t "$tab" '.spaces[].tabs[] | select(.id == $t) | .name')" = "$CODE_TAB" ]
}

# Ends this checkout's terminals of an agent that are not running its program (a
# shell herdr kept after claude exited, a dead headless), so it starts again.
reap_dead() {
  local t fg want=claude
  # The code agent is left alone while the code-changes tab is off (OCTOPILOT_CODE_TAB).
  if [ "$1" = "$CODE_AGENT" ] && [ "$OCTOPILOT_CODE_TAB" != 1 ]; then return 0; fi
  if [ "$1" = "$HEADLESS_AGENT" ]; then want=uv; fi
  for t in $("$HC" ls --json --label "octopilot.agent=$1" | jq -r '.terminals[].address'); do
    is_mine "$t" || continue
    if [ "$t" = "${HC_TERMINAL_ID:-}" ]; then continue; fi
    fg=$(foreground_of "$t")
    if [ "$fg" = "$want" ]; then continue; fi
    # No age rule: the engine's locks are held, so no shell is still starting here (a
    # restored one may be seconds old).
    case "$fg" in
      zsh|bash|sh|fish)
        # A shell left in the code tab is the tab's: add_code_tab starts the claude in it.
        if [ "$1" = "$CODE_AGENT" ] && in_code_tab "$t"; then continue; fi ;;
      *)
        # The code agent's terminal is the person's own: only a shell is reaped there.
        if [ "$1" = "$CODE_AGENT" ]; then continue; fi ;;
    esac
    end_terminal "$t"
  done
}

# "space tab pane" of a terminal as herdr-app shows it, if it shows it.
locate() {
  app_ls | jq -r --arg t "$1" '.spaces[] as $s | $s.tabs[] as $tab |
    $tab.terminals[] | select(.terminal == $t) | [$s.id, $tab.id, .pane] | @tsv'
}

# The id of a tab of a space by its name, if it has one. A worker's tab may take the same
# name: the hinted tab $3 (the one holding this checkout's expected terminal) wins when it
# is one of them, else the first named so.
tab_named() {
  local space=$1 name=$2 hint=${3:-} ids
  ids=$(app_ls | jq -r --arg s "$space" --arg n "$name" \
    '.spaces[] | select(.id == $s) | .tabs[] | select(.name == $n) | .id')
  if [ -n "$hint" ] && grep -qxF "$hint" <<<"$ids"; then
    echo "$hint"
    return 0
  fi
  head -n1 <<<"$ids"
}

# Waits (up to 15 s) until a tab named $2 shows in space $1, and prints its id: herdr-app applies
# a new tab in the background, so a read right after the write may not see it. $3 is tab_named's hint.
await_tab() {
  local i id
  for i in $(seq 30); do
    refresh_layout || return 1
    id=$(tab_named "$1" "$2" "${3:-}")
    if [ -n "$id" ]; then echo "$id"; return 0; fi
    sleep 0.5
  done
  echo "open-gui.sh: the $2 tab did not show in space $1" >&2
  return 1
}

# The tab of space $2 that holds this checkout's agent $1, if it runs there: a hint for tab_named.
agent_tab() {
  local t located
  t=$(find_agent "$1")
  if [ -z "$t" ]; then return 0; fi
  located=$(locate "$t")
  if [ -n "$located" ] && [ "$(cut -f1 <<<"$located")" = "$2" ]; then cut -f2 <<<"$located"; fi
}

# The tab the host's octopilot.chat or octopilot.kitchen record names, if any: a hint for the
# OCTOPILOT tab in tab_named.
recorded_main_tab() {
  local host v
  host=$(find_host)
  if [ -z "$host" ]; then return 0; fi
  for v in octopilot.chat octopilot.kitchen; do
    v=$(label_of "$host" "$v")
    if [ -n "$v" ]; then echo "${v%%:*}"; return 0; fi
  done
}

# True when herdr-app shows a space with this id.
space_exists() {
  app_ls | jq -e --arg s "$1" '.spaces[] | select(.id == $s)' >/dev/null
}

# Labels a terminal as an agent of this checkout: its name, its dir, and for a
# claude its session id.
name_agent() {
  local labels=("octopilot.agent=$2" "octopilot.dir=$DIR" "octopilot.state=$STATE_DIR")
  if [ -n "${3:-}" ]; then labels+=("octopilot.session=$3"); fi
  "$HC" label "$1" ${labels[@]+"${labels[@]}"} >/dev/null
}

# Starts an engine terminal of agent $6 (session $7, if any) with argv (JSON, unwrapped). Through
# hc it is hidden from birth (octopilot.space, no herdr.space); --terminals shows it in a pane.
# Prints its address.
start_engine_term() {
  local space=$1 pane=$2 direction=$3 argv=$4 name=$5 agent=$6 session=${7:-} created term p
  local labels=("octopilot.space=$space" "octopilot.agent=$agent" "octopilot.dir=$DIR" "octopilot.state=$STATE_DIR")
  if [ -n "$session" ]; then labels+=("octopilot.session=$session"); fi
  if [ "$TERMINALS" = 0 ]; then
    hc_start "$argv" 0 "$OCTOPILOT_ORCH_CWD" ${labels[@]+"${labels[@]}"}
    return
  fi
  if [ -n "$pane" ]; then
    created=$(app do pane.split --direction "$direction" --pane "$pane" \
      --argv "$(shell_argv "$argv")")
  else
    created=$(app do tab.new --space "$space" --argv "$argv" --focus false)
  fi
  term=$(jq -r '.terminal' <<<"$created")
  p=$(await_shown "$term" | cut -f3) || true
  if [ -n "$p" ]; then app do pane.rename --pane "$p" --name "$name" >/dev/null; fi
  name_agent "$term" "$agent" "$session"
  echo "$term"
}

# Names a mod pane (its id, then its name). Best effort: a pane that cannot be named
# is warned about, and its copy falls back to the only pane of its mod.
name_mod_pane() {
  local out
  if [ -z "$1" ]; then
    echo "open-gui.sh: no pane to name $2" >&2
    return 0
  fi
  if ! out=$("$APP" do pane.rename --pane "$1" --name "$2" 2>&1); then
    echo "open-gui.sh: could not name pane $1 $2: $out" >&2
  fi
}

# Starts the prompter, labelled with its claude's session: the recorded one resumed, else fresh.
add_prompter() {
  local session term recorded cwd argv
  recorded=$(recorded_session "$PROMPTER_AGENT")
  if [ -n "$recorded" ]; then
    IFS=$'\t' read -r session cwd <<<"$recorded"
    argv=$(session_argv "$session" "" "$cwd" "$MODEL_PROMPTER" resume)
  else
    session=$(new_session)
    argv=$(session_argv "$session" "/octopilot:prompter" "" "$MODEL_PROMPTER")
  fi
  term=$(start_engine_term "$1" "$2" "$3" "$argv" prompter "$PROMPTER_AGENT" "$session")
  echo "$term"
}

# Starts the engine's host (the headless, or the --terminals curses dashboard) beside pane
# $2 in direction $3, with argv $4, its pane named $5.
# Prints its address.
add_host() {
  local term
  term=$(start_engine_term "$1" "$2" "$3" "$4" "$5" "$HEADLESS_AGENT")
  echo "$term"
}

# The prompter in space $1, unless this checkout's runs (hidden from birth, see start_engine_term).
add_prompter_if_missing() {
  if [ -z "$(find_agent "$PROMPTER_AGENT")" ]; then add_prompter "$1" "" right >/dev/null; fi
}

# Waits (up to 15 s each) until the engine's terminals run their programs, so unpark_engine finds
# them, then shows them (--show-engine). A terminal still in its shell is warned about.
show_engine() {
  local label t
  for label in "$HEADLESS_AGENT" "$PROMPTER_AGENT"; do
    t=$(find_labelled "$label")
    if [ -n "$t" ] && ! await_program "$t"; then
      echo "open-gui.sh: the $label terminal ($t) is still in its shell; it may not be shown" >&2
    fi
  done
  unpark_engine "$1"
}

# The engine's helpers in space $1, those that are missing (hidden from birth, see start_engine_term).
# A new host is not looked for here: find_agent skips a bare shell, so a host just started would be
# started again.
add_engine_agents() {
  if [ -z "$(find_agent "$HEADLESS_AGENT")" ]; then
    add_host "$1" "" down "$(headless_argv)" headless >/dev/null
  fi
  add_prompter_if_missing "$1"
}

# The prompter on the left of the dashboard pane $2 (--terminals). pane.split only goes
# right or down, so it is split right and swapped with the dashboard.
add_prompter_left() {
  local term prompter
  term=$(add_prompter "$1" "$2" right)
  refresh_layout || exit 1
  prompter=$(locate "$term" | cut -f3)
  if [ -n "$prompter" ]; then app do pane.swap --pane "$prompter" --target "$2" >/dev/null; fi
}

# The pane a terminal's label records as <tab>:<pane>, when the tab is $3; else nothing.
# A record of another tab (closed since) is never trusted.
recorded_pane() {
  local v
  v=$("$HC" get "$1" --json | jq -r --arg k "$2" '.labels[$k] // empty' 2>/dev/null || true)
  case "$v" in
    "$3:"*) echo "${v#*:}" ;;
  esac
}

# The pane of mod $2 named $3 in tab $1, from the layout's mods (a mod pane is named by its
# pane_name), if the tab has one. The layout is the record's fallback: a missing or stale record
# is found again here.
mod_pane_in() {
  app_ls | jq -r --arg t "$1" --arg m "$2" --arg n "$3" \
    '[.spaces[].tabs[] | select(.id == $t) | .mods[]? | select(.mod == $m and .name == $n) | .pane][0] // empty'
}

# Records a <tab>:<pane> label on a terminal. Best effort: a refusal is warned about.
record_label() {
  local out
  if [ -z "$1" ]; then
    echo "open-gui.sh: no terminal to record $2 on; $2 is not recorded" >&2
    return 0
  fi
  if ! out=$("$HC" label "$1" "$2=$3" 2>&1); then
    echo "open-gui.sh: could not record $2 on $1: $out" >&2
  fi
}

# True when OCTOPILOT tab $1 is to be rebuilt: it holds no terminal and its dashboard mod is another
# state dir's, has no state_dir prop, or runs under an older pane name (see close_stale_main_tab).
# A tab that holds a terminal is left alone, and so is one whose dashboard is this state's (or whose
# pane name the layout does not report).
main_tab_stale() {
  local tab=$1 mod state name
  if [ -n "$(tab_terminals "$tab")" ]; then return 1; fi
  mod=$(app_ls | jq -c --arg t "$tab" '[.spaces[].tabs[] | select(.id == $t) | .mods[]? |
    select(.mod == "octopilot-dashboard")][0] // empty')
  if [ -z "$mod" ]; then return 1; fi
  state=$(jq -r '.props.state_dir // empty' <<<"$mod")
  name=$(jq -r '.name // empty' <<<"$mod")
  if [ -n "$state" ] && [ "$(real_path "$state")" = "$STATE_REAL" ] \
    && { [ -z "$name" ] || [ "$name" = "$(pane_name "$DASHBOARD_PANE")" ]; }; then
    return 1
  fi
  return 0
}

# Closes the OCTOPILOT tab of space $1 when main_tab_stale says so, so add_main_tab builds it again.
close_stale_main_tab() {
  local space=$1 tab i
  tab=$(tab_named "$space" "$MAIN_TAB" "$(recorded_main_tab)")
  if [ -z "$tab" ] || ! main_tab_stale "$tab"; then return 0; fi
  echo "open-gui.sh: the $MAIN_TAB tab's dashboard is of another state or an older pane; rebuilding the tab" >&2
  app do tab.close --id "$tab" >/dev/null
  for i in $(seq 30); do
    refresh_layout || exit 1
    if [ "$(tab_named "$space" "$MAIN_TAB")" != "$tab" ]; then return 0; fi
    sleep 0.5
  done
  echo "open-gui.sh: the old $MAIN_TAB tab ($tab) did not close; it is left as it is" >&2
}

# The OCTOPILOT tab, unless the space has one: the dashboard mod, and the chat
# mod (the prompter) beside it. The chat's pane is recorded on the host
# (octopilot.chat=<tab>:<pane>) so the kitchen can split from it (the layout's terminals do not list mods).
add_main_tab() {
  local created chat pane tab
  refresh_layout || exit 1
  close_stale_main_tab "$1"
  if [ -n "$(tab_named "$1" "$MAIN_TAB" "$(recorded_main_tab)")" ]; then return 0; fi
  created=$(app do tab.new --space "$1" --name "$MAIN_TAB" \
    --mod octopilot-chat --props "$PROMPTER_PROPS" --focus false)
  chat=$(jq -r '.pane // empty' <<<"$created")
  tab=$(jq -r '.tab // empty' <<<"$created")
  if [ -z "$chat" ]; then
    echo "open-gui.sh: the $MAIN_TAB tab has no pane to split the dashboard from" >&2
    exit 1
  fi
  name_mod_pane "$chat" "$(pane_name "$PROMPTER_PANE")"
  created=$(app do pane.split --direction right --pane "$chat" \
    --mod octopilot-dashboard --props "$DASH_PROPS")
  pane=$(jq -r '.pane // empty' <<<"$created")
  name_mod_pane "$pane" "$(pane_name "$DASHBOARD_PANE")"
  if [ -z "$tab" ]; then tab=$(await_tab "$1" "$MAIN_TAB" "$(recorded_main_tab)") || tab=""; fi
  if [ -n "$chat" ] && [ -n "$tab" ]; then record_label "$(await_host)" octopilot.chat "$tab:$chat"; fi
}

# Sizes the kitchen (pane $1, in tab $2) to its minimum plus KITCHEN_PX: herdr resizes
# only panes on screen, so the tab is shown first. $3 is 1 when the kitchen is the top
# pane (above the chat): its "up" shrinks it and "down" grows it; below the chat it is
# the other way round. Best effort: a refused move is warned about, and the kitchen
# keeps the split's size.
size_kitchen() {
  local out shrink=down grow=up
  if [ "$3" = 1 ]; then shrink=up; grow=down; fi
  "$APP" do tab.select --id "$2" >/dev/null 2>&1 || true
  "$APP" do pane.resize --direction "$shrink" --pane "$1" --px 10000 >/dev/null 2>&1 || true
  sleep 0.5
  if ! out=$("$APP" do pane.resize --direction "$grow" --pane "$1" --px "$KITCHEN_PX" 2>&1); then
    echo "open-gui.sh: could not size pane $1 to $KITCHEN_PX px: $out" >&2
  fi
}

# The kitchen above the chat in the OCTOPILOT tab (space $1), once. The host records
# the kitchen and the chat as <tab>:<pane>; a record counts only in this space's
# OCTOPILOT tab, and a pane is kept while pane.rename finds it. A missing or stale record
# is found again from the tab's mod panes by name. Best effort: what cannot be done is
# warned about and the run goes on.
add_kitchen() {
  local space=$1 host main kitchen chat created top out
  refresh_layout || exit 1
  host=$(await_host) || host=""
  main=$(await_tab "$space" "$MAIN_TAB" "$(recorded_main_tab)") || main=""
  if [ -z "$host" ] || [ -z "$main" ]; then
    echo "open-gui.sh: no $MAIN_TAB tab or $HEADLESS_AGENT agent to add the $KITCHEN_PANE pane to" >&2
    return 0
  fi
  kitchen=$(recorded_pane "$host" octopilot.kitchen "$main")
  if [ -n "$kitchen" ] \
    && "$APP" do pane.rename --pane "$kitchen" --name "$(pane_name "$KITCHEN_PANE")" >/dev/null 2>&1; then
    return 0
  fi
  # A missing or stale record: the kitchen mod's pane of this name in the tab is kept, and recorded.
  kitchen=$(mod_pane_in "$main" octopilot-kitchen "$(pane_name "$KITCHEN_PANE")")
  if [ -n "$kitchen" ]; then
    record_label "$host" octopilot.kitchen "$main:$kitchen"
    return 0
  fi
  chat=$(recorded_pane "$host" octopilot.chat "$main")
  if [ -z "$chat" ] \
    || ! "$APP" do pane.rename --pane "$chat" --name "$(pane_name "$PROMPTER_PANE")" >/dev/null 2>&1; then
    # A missing or stale record: the chat mod's pane of this name in the tab is recorded again.
    chat=$(mod_pane_in "$main" octopilot-chat "$(pane_name "$PROMPTER_PANE")")
    if [ -z "$chat" ]; then
      echo "open-gui.sh: the $PROMPTER_PANE pane is not in the $MAIN_TAB tab, so the $KITCHEN_PANE" \
        "pane is not added" >&2
      return 0
    fi
    record_label "$host" octopilot.chat "$main:$chat"
  fi
  if ! created=$("$APP" do pane.split --direction down --pane "$chat" --mod octopilot-kitchen \
    --props "$KITCHEN_PROPS" 2>&1); then
    echo "open-gui.sh: could not split the $KITCHEN_PANE pane from the chat: $created" >&2
    return 0
  fi
  kitchen=$(jq -r '.pane // empty' <<<"$created" 2>/dev/null || true)
  if [ -z "$kitchen" ]; then
    echo "open-gui.sh: no pane came back for the $KITCHEN_PANE mod" >&2
    return 0
  fi
  name_mod_pane "$kitchen" "$(pane_name "$KITCHEN_PANE")"
  # Moved above the chat at creation only: a kept kitchen is never moved on a rerun.
  top=0
  if out=$("$APP" do pane.swap --pane "$kitchen" --target "$chat" 2>&1); then
    top=1
  else
    echo "open-gui.sh: could not move the $KITCHEN_PANE pane above the chat: $out" >&2
  fi
  size_kitchen "$kitchen" "$main" "$top"
  record_label "$host" octopilot.kitchen "$main:$kitchen"
}

# The code agent's claude, an hc terminal in its tab (herdr.tab, a new id unless $2 is the tab of
# a bare shell that starts it): its recorded session resumed in its folder, else a fresh one
# started in this checkout. Kept after claude exits, as the worker tabs are. Prints its terminal.
start_code_tab() {
  local space=$1 tab=$2 session recorded cwd argv term
  if [ "$OCTOPILOT_CODE_TAB" != 1 ]; then return 1; fi
  recorded=$(recorded_session "$CODE_AGENT")
  if [ -n "$recorded" ]; then
    IFS=$'\t' read -r session cwd <<<"$recorded"
    argv=$(session_argv "$session" "" "$cwd" "$MODEL_CODE" resume)
  else
    session=$(new_session)
    argv=$(session_argv "$session" "" "$CODE_CWD" "$MODEL_CODE")
  fi
  if [ -z "$tab" ]; then tab=$(new_tab_id); fi
  term=$(hc_start "$argv" 1 "$CODE_CWD" "herdr.space=$space" "herdr.tab=$tab" \
    "octopilot.agent=$CODE_AGENT" "octopilot.dir=$DIR" "octopilot.state=$STATE_DIR" \
    "octopilot.session=$session")
  echo "$term"
}

# The terminals a tab holds, by id (its mod panes are not terminals).
tab_terminals() {
  app_ls | jq -r --arg t "$1" '.spaces[].tabs[] | select(.id == $t) | .terminals[].terminal'
}

# Waits (up to 15 s) until a terminal shows in a tab, and prints its "space tab pane".
# herdr applies new terminals, keep and park in the background, and a remote herdr-app
# lists them a moment later, so the callers wait for them.
await_shown() {
  local i located
  for i in $(seq 30); do
    refresh_layout || return 1
    located=$(locate "$1")
    if [ -n "$located" ]; then echo "$located"; return 0; fi
    sleep 0.5
  done
  echo "open-gui.sh: $1 did not show in a tab" >&2
  return 1
}

# Shows a parked code agent in its space (labelled, else terminal.keep), never moving one
# that is shown. Prints its "space tab pane" only when it is in $space, alone in its tab.
show_code_tab() {
  local space=$1 code=$2 located out
  refresh_layout || return 1
  if [ -z "$(locate "$code")" ]; then
    local tab_label=()
    # Without a window, a code agent with no tab of its own gets one, so the pending layout lists it.
    if [ "$HAVE_WINDOW" = 0 ] && [ -z "$(label_of "$code" herdr.tab)" ]; then
      tab_label=("herdr.tab=$(new_tab_id)")
    fi
    "$HC" label "$code" "herdr.space=$space" "octopilot.space=$space" ${tab_label[@]+"${tab_label[@]}"} >/dev/null
    refresh_layout || return 1
    if [ -z "$(locate "$code")" ] && [ "$HAVE_WINDOW" = 1 ]; then
      if ! out=$(app_listed do terminal.keep --terminal "$code"); then
        echo "open-gui.sh: could not show the $CODE_AGENT terminal ($code): $out" >&2
        return 1
      fi
    fi
  fi
  if [ "$HAVE_WINDOW" = 1 ]; then
    located=$(await_shown "$code") || return 1
  else
    # herdr-core lists a terminal it has just started: no wait for a window to show it.
    located=$(locate "$code")
    if [ -z "$located" ]; then
      echo "open-gui.sh: the $CODE_AGENT terminal ($code) is not in a tab of this space" >&2
      return 1
    fi
  fi
  if [ "$(cut -f1 <<<"$located")" != "$space" ] \
    || [ "$(tab_terminals "$(cut -f2 <<<"$located")")" != "$code" ]; then
    echo "open-gui.sh: the $CODE_AGENT terminal ($code) is not alone in a tab of" \
      "this space; left as it is" >&2
    return 1
  fi
  echo "$located"
}

# Closes the octopilot-side panel an earlier run put beside the code agent (its pane $3 in
# tab $2), and removes the agent's octopilot.side label. The panel is closed only when the
# label names this tab and pane.rename finds that pane: that proves the pane exists, not that
# it is ours, so the agent's own pane is never closed here.
drop_side_panel() {
  local code=$1 tab=$2 pane=$3 side
  side=$(recorded_pane "$code" octopilot.side "$tab")
  if [ -n "$side" ] && [ "$side" != "$pane" ] \
    && "$APP" do pane.rename --pane "$side" --name "$(pane_name octopilot-side)" >/dev/null 2>&1; then
    app do pane.close --pane "$side" >/dev/null
  fi
  if "$HC" get "$code" --json | jq -e '.labels["octopilot.side"]' >/dev/null 2>&1; then
    "$HC" label "$code" octopilot.side= >/dev/null
  fi
}

# The code-changes tab: the code agent's claude. A rerun converts the previous chat tab
# or a parked agent, never ending its claude; a tab holding another terminal is refused, unless
# it holds only bare shells and no agent runs: the claude starts in that tab, then the shells end.
add_code_tab() {
  local space=$1 old code located t into="" shells="" s
  if [ "$OCTOPILOT_CODE_TAB" != 1 ]; then return 0; fi
  refresh_layout || exit 1
  code=$(find_agent "$CODE_AGENT")
  old=$(tab_named "$space" "$CODE_TAB" "$(agent_tab "$CODE_AGENT" "$space")")
  if [ -n "$old" ]; then
    for t in $(tab_terminals "$old"); do
      if [ "$t" = "$code" ]; then continue; fi
      # Still listed by the tab, but gone to hc (ended by hand): not in the way.
      if ! "$HC" get "$t" --json >/dev/null 2>&1; then continue; fi
      if is_code_shell "$t"; then
        # Its claude is elsewhere: the shell is ended, as reap_dead would. Else the claude starts here.
        if [ -n "$code" ]; then end_terminal "$t"; else shells+="$t "; fi
        continue
      fi
      if [ "$t" = "${HC_TERMINAL_ID:-}" ]; then
        echo "open-gui.sh: the $CODE_TAB tab holds $t, this run's own terminal;" \
          "run Open Octopilot from another terminal" >&2
      else
        echo "open-gui.sh: the $CODE_TAB tab holds $t, which is not the $CODE_AGENT agent;" \
          "close it first" >&2
      fi
      exit 1
    done
  fi
  if [ -z "$code" ]; then
    if [ -n "$shells" ]; then
      into=$old
    elif [ -n "$old" ]; then
      # What is left of the old tab holds no terminal: mods only, at most an earlier panel.
      window_only code_tab_close "closing the old $CODE_TAB tab" app do tab.close --id "$old" >/dev/null
      old=""
    fi
    code=$(start_code_tab "$space" "$into")
    for s in $shells; do end_terminal "$s"; done
  fi
  located=$(show_code_tab "$space" "$code") || return 0
  t=$(cut -f2 <<<"$located")
  # The old tab holds no terminal now (checked above, and the agent is in $t): mods only.
  if [ -n "$old" ] && [ "$old" != "$t" ]; then
    window_only code_tab_close "closing the old $CODE_TAB tab" app do tab.close --id "$old" >/dev/null
  fi
  if [ "$HAVE_WINDOW" = 1 ] || ! tab_is_named "$t" "$CODE_TAB"; then
    window_only code_tab_name "naming the $CODE_TAB tab" app do tab.rename --id "$t" --name "$CODE_TAB" >/dev/null
  fi
  # Without a window, the side panel is only there when the agent's octopilot.side label names one.
  if [ "$HAVE_WINDOW" = 1 ] || [ -n "$(label_of "$code" octopilot.side)" ]; then
    window_only code_side_panel "the side panel of the $CODE_TAB tab" drop_side_panel "$code" "$t" "$(cut -f3 <<<"$located")"
  fi
}

# The --terminals code tab: a terminal tab with its claude, resumed when the launcher recorded
# one, else started in this checkout, unless this checkout's code agent runs already (another
# checkout's is left alone).
add_code_terminal_tab() {
  local created recorded session="" cwd="" argv
  if [ "$OCTOPILOT_CODE_TAB" != 1 ]; then return 0; fi
  if [ -n "$(find_agent "$CODE_AGENT")" ]; then return 0; fi
  recorded=$(recorded_session "$CODE_AGENT")
  if [ -n "$recorded" ]; then
    IFS=$'\t' read -r session cwd <<<"$recorded"
    argv=$(session_argv "$session" "" "$cwd" "$MODEL_CODE" resume)
  else
    argv=$(session_argv "" "" "" "$MODEL_CODE")
  fi
  created=$(app do tab.new --space "$1" --name "$CODE_TAB" --folder "$CODE_CWD" \
    --argv "$argv" --focus false)
  name_agent "$(jq -r '.terminal' <<<"$created")" "$CODE_AGENT" "$session"
}

# The terminal of a dashboard.sh run as the TUI layout's curses dashboard, if
# the space has one: a second dashboard loop next to the headless one. herdr-app
# runs an argv inside a shell, so the foreground's argv and the pane's name
# (`dashboard`, as the TUI layout's builder gives it) count too.
legacy_dashboard() {
  local t
  for t in $(app_ls | jq -r --arg s "$1" \
    '.spaces[] | select(.id == $s) | .tabs[].terminals[] |
      select(.name == "dashboard") | .terminal'); do
    echo "$t"
    return 0
  done
  for t in $(app_ls | jq -r --arg s "$1" \
    '.spaces[] | select(.id == $s) | .tabs[].terminals[].terminal'); do
    if "$HC" get "$t" --json | jq -e '[(.argv // []), (.foreground.argv // [])] |
      any(join(" ") | test("dashboard[.]sh") and (test("--headless") | not))' >/dev/null; then
      echo "$t"
      return 0
    fi
  done
}

# Closes this terminal's own pane, so no idle launcher tab stays behind (a tab
# whose last pane closes goes with it). Never the tab itself: it may hold panes
# that are not ours. Without a window, herdr-core ends this terminal (hc kill).
close_launcher() {
  local located pane code
  if [ -z "${HC_TERMINAL_ID:-}" ]; then return 0; fi
  # Run from the code agent's own terminal: its pane is the agent's, never closed here.
  code=$(find_agent "$CODE_AGENT")
  if [ "$HC_TERMINAL_ID" = "$code" ]; then return 0; fi
  if [ "$HAVE_WINDOW" = 0 ]; then
    # A labelled terminal is an agent's (a bare code shell, the headless, a worker): never ended here.
    if [ -n "$(label_of "$HC_TERMINAL_ID" octopilot.agent)" ]; then return 0; fi
    "$HC" kill "$HC_TERMINAL_ID" >/dev/null || echo "open-gui.sh: could not end this terminal ($HC_TERMINAL_ID)" >&2
    return 0
  fi
  refresh_layout || exit 1
  located=$(locate "$HC_TERMINAL_ID") || return 0
  IFS=$'\t' read -r _ _ pane <<<"$located"
  if [ -z "$pane" ]; then return 0; fi
  app do pane.close --pane "$pane" >/dev/null
}

# The space of an engine terminal: its herdr.space label, or octopilot.space once
# park_engine parked it (parking removes herdr.space).
space_of() {
  "$HC" get "$1" --json | jq -r '.labels["herdr.space"] // .labels["octopilot.space"] // empty'
}

# This checkout's engine terminals that have no pane, as "label address" lines.
parked_engine() {
  local label t
  for label in "$HEADLESS_AGENT" "$PROMPTER_AGENT"; do
    t=$(find_agent "$label")
    if [ -n "$t" ] && [ -z "$(locate "$t")" ]; then echo "$label $t"; fi
  done
}

# Shows the parked engine terminals of this checkout again, each labelled with its space
# first (as show_code_tab does). The first takes a tab named engine, the others go beside
# it after the host is focused. One that does not show in this space's engine tab
# is parked again, and a refused one stays parked (both warned about).
unpark_engine() {
  local space=$1 label t tab located out lspace ltab
  local keep
  for label in "$HEADLESS_AGENT" "$PROMPTER_AGENT"; do
    refresh_layout || exit 1
    t=$(find_agent "$label")
    if [ -z "$t" ] || [ -n "$(locate "$t")" ]; then continue; fi
    "$HC" label "$t" "herdr.space=$space" "octopilot.space=$space" >/dev/null
    tab=$(tab_named "$space" "$ENGINE_TAB" "$(agent_tab "$HEADLESS_AGENT" "$space")")
    keep=(--terminal "$t")
    if [ -n "$tab" ]; then
      keep+=(--place right)
      "$APP" do agent.focus --terminal "$(find_host)" >/dev/null 2>&1 || true
    fi
    # Kept only when still not listed: a lagging listing may show it by now (as show_code_tab).
    if [ -z "$(locate "$t")" ]; then
      if ! out=$(app_listed do terminal.keep ${keep[@]+"${keep[@]}"}); then
        echo "open-gui.sh: could not show the $label terminal ($t): $out" >&2
        continue
      fi
    fi
    if ! located=$(await_shown "$t"); then continue; fi
    IFS=$'\t' read -r lspace ltab _ <<<"$located"
    if [ "$lspace" != "$space" ] || { [ -n "$tab" ] && [ "$ltab" != "$tab" ]; }; then
      echo "open-gui.sh: the $label terminal ($t) did not show in the $ENGINE_TAB tab of" \
        "this space; parked again" >&2
      "$APP" do terminal.park --terminal "$t" >/dev/null 2>&1 || true
      continue
    fi
    if [ -z "$tab" ]; then app do tab.rename --id "$ltab" --name "$ENGINE_TAB" >/dev/null; fi
  done
}

# Parks the engine's terminals (the default; --show-engine skips it): their panes go, the
# processes keep running, and the engine tab goes away. The host's space stays in a label (octopilot.space) for
# space_of. The code agent is not an engine terminal.
park_engine() {
  local space=$1 label t
  if [ "$HIDE_ENGINE" = 0 ]; then return 0; fi
  for label in "$HEADLESS_AGENT" "$PROMPTER_AGENT"; do
    t=$(find_agent "$label")
    refresh_layout || exit 1
    if [ -z "$t" ] || [ -z "$(locate "$t")" ]; then continue; fi
    if [ "$label" = "$HEADLESS_AGENT" ]; then
      "$HC" label "$t" "octopilot.space=$space" >/dev/null
    fi
    app do terminal.park --terminal "$t" >/dev/null
  done
}

# Ends this checkout's engine terminals, by label: their space is gone, so octopilot is
# stopped and built again. Never the code agent: it is the person's own claude session.
stop_engine() {
  local label t
  for label in "$HEADLESS_AGENT" "$PROMPTER_AGENT"; do
    for t in $("$HC" ls --json --label "octopilot.agent=$label" | jq -r '.terminals[].address'); do
      if is_mine "$t"; then end_terminal "$t"; fi
    done
  done
}

# The space of this checkout's octopilot-dashboard mod pane (its props name this checkout's dir
# and state dir), if the core lists one. Empty: none.
dashboard_space() {
  local s st
  while IFS=$'\t' read -r s st; do
    if [ -n "$st" ] && [ "$(real_path "$st")" = "$STATE_REAL" ]; then echo "$s"; return 0; fi
  done < <(app_ls | jq -r --arg d "$DIR" '.spaces[] | .id as $s |
    .tabs[].mods[]? | select(.mod == "octopilot-dashboard" and .props.dir == $d) |
    [$s, (.props.state_dir // "")] | @tsv')
}

# The space a new host starts in: the one of a terminal labelled with this checkout's dir,
# never a match by name. Empty: a new space. ORCH is the last fallback, for a migrated space.
# Without a labelled terminal, the space of this checkout's dashboard mod pane.
existing_space() {
  local label t s
  for label in "$CODE_AGENT" "$HEADLESS_AGENT" "$PROMPTER_AGENT" "$ORCH_AGENT"; do
    t=$(find_labelled "$label")
    if [ -z "$t" ]; then continue; fi
    s=$(space_of "$t")
    if [ -n "$s" ] && space_exists "$s"; then echo "$s"; return 0; fi
  done
  dashboard_space
}

# The terminal that keeps a retired agent's chat and kitchen labels until the new host
# takes them: this checkout's prompter, else its code agent. Empty if neither runs.
records_holder() {
  local t
  t=$(find_agent "$PROMPTER_AGENT")
  if [ -z "$t" ]; then t=$(find_agent "$CODE_AGENT"); fi
  echo "$t"
}

# This checkout's curses dashboard of the TUI layout in space $1, if any: unlabelled, run
# from this checkout's dashboard.sh, never the labelled host.
own_curses_dashboard() {
  local t
  if [ -z "$1" ]; then return 0; fi
  for t in $(app_ls | jq -r --arg s "$1" \
    '.spaces[] | select(.id == $s) | .tabs[].terminals[].terminal'); do
    if "$HC" get "$t" --json | jq -e --arg d "$DIR/dashboard.sh" '
      (.labels["octopilot.agent"] == null) and
      ([(.argv // []), (.foreground.argv // [])] |
        any(join(" ") | contains($d) and (contains("--headless") | not)))' >/dev/null; then
      echo "$t"
      return 0
    fi
  done
}

# Retires this checkout's agent of an earlier launcher (octopilot.agent=octopilot), with its
# headless and its old curses dashboard (old code). Its chat and kitchen labels move to
# records_holder; the prompter keeps running.
retire_orchestrator() {
  local space=$1 t v holder retired=0
  holder=$(records_holder)
  for t in $("$HC" ls --json --label "octopilot.agent=$ORCH_AGENT" | jq -r '.terminals[].address'); do
    if ! is_mine "$t"; then
      echo "open-gui.sh: the $ORCH_AGENT agent ($t) runs from another octopilot; left as it is" >&2
      continue
    fi
    echo "open-gui.sh: retiring the $ORCH_AGENT agent ($t)" >&2
    for v in octopilot.chat octopilot.kitchen; do
      if [ -z "$(label_of "$t" "$v")" ]; then continue; fi
      if [ -n "$holder" ]; then
        record_label "$holder" "$v" "$(label_of "$t" "$v")"
      else
        echo "open-gui.sh: no prompter or code agent keeps $v; add it by hand" >&2
      fi
    done
    end_terminal "$t"
    retired=1
  done
  if [ "$retired" = 0 ]; then return 0; fi
  t=$(find_agent "$HEADLESS_AGENT")
  if [ -n "$t" ]; then
    echo "open-gui.sh: ending this checkout's $HEADLESS_AGENT agent ($t): it runs the old code" >&2
    end_terminal "$t"
  fi
  t=$(own_curses_dashboard "$space")
  if [ -n "$t" ]; then
    echo "open-gui.sh: ending the old curses dashboard ($t) of the TUI layout" >&2
    end_terminal "$t"
  fi
  if [ -n "$(find_agent "$PROMPTER_AGENT")" ]; then
    echo "open-gui.sh: the prompter keeps its chat: /clear it, then run /octopilot:prompter" >&2
  fi
}

# Moves the chat and kitchen labels a retired agent left on records_holder to the new host
# (argument), and clears them there, so a kept OCTOPILOT tab can take its kitchen.
keep_saved_records() {
  local holder v value
  holder=$(records_holder)
  if [ -z "$holder" ]; then return 0; fi
  for v in octopilot.chat octopilot.kitchen; do
    value=$(label_of "$holder" "$v")
    if [ -z "$value" ]; then continue; fi
    record_label "$1" "$v" "$value"
    # Cleared from the holder only once the host shows the value.
    if [ "$(label_of "$1" "$v")" = "$value" ]; then "$HC" label "$holder" "$v=" >/dev/null; fi
  done
}

# The pane of this checkout's prompter when it is in tab $2 of space $1, so a host can be
# split beside it; nothing otherwise.
prompter_pane_in() {
  local t located
  t=$(find_agent "$PROMPTER_AGENT")
  if [ -z "$t" ] || [ -z "$2" ]; then return 0; fi
  located=$(locate "$t")
  if [ -n "$located" ] && [ "$(cut -f1 <<<"$located")" = "$1" ] \
    && [ "$(cut -f2 <<<"$located")" = "$2" ]; then
    cut -f3 <<<"$located"
  fi
}

# Writes layout.json: the names and props of the layout this run builds, for the finisher
# (scan.sh layout-plan reads it). Bash is its only writer.
write_layout() {
  local tmp="$STATE_DIR/layout.json.tmp.$$"
  jq -n --arg space "$1" --arg label "$LABEL" --arg main "$MAIN_TAB" --arg engine "$ENGINE_TAB" \
    --arg code "$CODE_TAB" --arg code_on "$OCTOPILOT_CODE_TAB" \
    --arg dash "$(pane_name "$DASHBOARD_PANE")" --arg chat "$(pane_name "$PROMPTER_PANE")" \
    --arg kitchen "$(pane_name "$KITCHEN_PANE")" --argjson dash_mod "$DASH_PROPS" \
    --argjson chat_mod "$PROMPTER_PROPS" --argjson kitchen_mod "$KITCHEN_PROPS" \
    --argjson px "$KITCHEN_PX" --arg hide "$HIDE_ENGINE" --arg settle "$SETTLE_WORKER_TABS" '{
      version: 1, space: $space, label: $label,
      tabs: {main: $main, engine: $engine, code: (if $code_on == "1" then $code else null end)},
      panes: {dashboard: $dash, chat: $chat, kitchen: $kitchen, headless: "headless"},
      mods: {dashboard: $dash_mod, chat: $chat_mod, kitchen: $kitchen_mod},
      kitchen_px: $px, hide_engine: ($hide == "1"), settle_worker_tabs: ($settle == "1")
    }' >|"$tmp"
  mv -f "$tmp" "$STATE_DIR/layout.json"
}

# The checks that decide whether a window step is still missing, for a run without a window: each
# reads the layout as it is now, so such a run records a window step only when it would change
# something (a rerun records nothing). With a window every step runs, as before.
# True when space $1 has the name LABEL (a pending space has none).
space_named() {
  refresh_layout || exit 1
  [ "$(app_ls | jq -r --arg s "$1" '[.spaces[] | select(.id == $s) | (.name // "")][0] // ""')" = "$LABEL" ]
}

# True when tab $1 has the name $2.
tab_is_named() {
  refresh_layout || exit 1
  [ "$(app_ls | jq -r --arg t "$1" '[.spaces[].tabs[] | select(.id == $t) | (.name // "")][0] // ""')" = "$2" ]
}

# True when the OCTOPILOT tab of space $1 is missing, or is one close_stale_main_tab rebuilds.
main_tab_missing() {
  local tab
  refresh_layout || exit 1
  tab=$(tab_named "$1" "$MAIN_TAB" "$(recorded_main_tab)")
  if [ -z "$tab" ]; then return 0; fi
  main_tab_stale "$tab"
}

# True when the OCTOPILOT tab of space $1 lists its kitchen pane and is not to be rebuilt.
kitchen_listed() {
  local tab
  refresh_layout || exit 1
  tab=$(tab_named "$1" "$MAIN_TAB" "$(recorded_main_tab)")
  [ -n "$tab" ] && ! main_tab_stale "$tab" \
    && [ -n "$(mod_pane_in "$tab" octopilot-kitchen "$(pane_name "$KITCHEN_PANE")")" ]
}

# True when the space's OCTOPILOT, code and engine tabs (those it has) are its first tabs, in that
# order, as place_tabs leaves them. Read by name, so a worker tab with one of those names may fool it.
tabs_in_place() {
  refresh_layout || exit 1
  app_ls | jq -e --arg s "$1" --arg m "$MAIN_TAB" --arg c "$CODE_TAB" --arg e "$ENGINE_TAB" '
    [.spaces[] | select(.id == $s) | .tabs[] | (.name // "")] as $names
    | [$m, $c, $e] | map(select(. as $n | $names | index($n) != null)) as $want
    | $names[:($want | length)] == $want' >/dev/null
}

# True when an engine terminal of this checkout is in a pane ($1: shown) or in none ($1: parked).
# The host is taken by its address ($host): a host just started may still be in its shell.
engine_in_pane() {
  local t
  refresh_layout || exit 1
  for t in "$host" "$(find_labelled "$PROMPTER_AGENT")"; do
    if [ -z "$t" ]; then continue; fi
    if [ "$1" = shown ] && [ -n "$(locate "$t")" ]; then return 0; fi
    if [ "$1" = parked ] && [ -z "$(locate "$t")" ]; then return 0; fi
  done
  return 1
}

# Records what this run leaves for a window: layout.json, and layout-pending with the window steps
# it skipped. A run with a window did them all, so it removes layout-pending.
record_layout() {
  local steps
  write_layout "$1"
  if [ "$HAVE_WINDOW" = 1 ]; then rm -f "$PENDING_FILE"; return 0; fi
  steps=$(argv_json ${SKIPPED_STEPS[@]+"${SKIPPED_STEPS[@]}"} | jq -c 'unique')
  if [ "$steps" = "[]" ]; then rm -f "$PENDING_FILE"; return 0; fi
  jq -nc --arg space "$1" --argjson steps "$steps" '{space: $space, steps: $steps}' >|"$PENDING_FILE"
}

# Runs at the end of every path that did its work: the one-line note of the window steps left
# for later, the engine parked (the GUI layout, unless --show-engine), then the launcher's own pane.
finish() {
  local space=$1
  trap - EXIT
  if [ "$HAVE_WINDOW" = 0 ] && [ -f "$PENDING_FILE" ]; then
    echo "open-gui.sh: the window steps ($(jq -r '.steps | join(", ")' "$PENDING_FILE")) are left for a run" \
      "with a herdr-app window on $(uname -n) (layout-pending)" >&2
  fi
  flush_log
  if [ "$CLOSE_LAUNCHER" = 1 ]; then close_launcher; fi
}

# Runs after the space, its tabs and the park: restores the workers (a refusal is only warned
# about), releases the engine's locks, then requests a tick. Success paths only: a failure
# exits first, and the exit releases the locks.
restore_and_tick() {
  # The workers' children do not keep the locks, as in herdr-app and hc above.
  # OCTOPILOT_LAUNCHER_LOCKED: the locks are held, so a restored shell is bare at once (scan.py).
  if ! env "${envs[@]}" OCTOPILOT_LAUNCHER_LOCKED=1 "$DIR/scan.sh" restore-sessions 8>&- 9>&-; then
    echo "open-gui.sh: restore-sessions refused; no worker was reopened (see above)" >&2
  fi
  exec 9>&- 8>&-
  if ! env "${envs[@]}" "$DIR/scan.sh" request tick; then
    echo "open-gui.sh: could not request a tick; the engine ticks on its own schedule" >&2
  fi
}

# Names the space LABEL, best effort: space.new's name is not always kept, and an unnamed
# space is called after its first terminal's folder. A refusal is warned about, never fatal.
name_space() {
  local name out
  refresh_layout || exit 1
  name=$(app_ls | jq -r --arg s "$1" '.spaces[] | select(.id == $s) | .name') || true
  if [ "$name" = "$LABEL" ]; then return 0; fi
  if ! out=$("$APP" do space.rename --id "$1" --name "$LABEL" 2>&1); then
    echo "open-gui.sh: could not name space $1 $LABEL: $out" >&2
  fi
}

# Puts the space's tabs in order: OCTOPILOT first, the code tab second, the engine tab third,
# each only when it is present (the default parks the engine's, so its tab is not there).
# Worker tabs opened later land after them.
place_tabs() {
  local space=$1 tab engine
  refresh_layout || exit 1
  tab=$(tab_named "$space" "$MAIN_TAB" "$(recorded_main_tab)")
  if [ -n "$tab" ]; then app do tab.move --id "$tab" --index 1 >/dev/null; fi
  tab=$(tab_named "$space" "$CODE_TAB" "$(agent_tab "$CODE_AGENT" "$space")")
  if [ -n "$tab" ]; then app do tab.move --id "$tab" --index 2 >/dev/null; fi
  engine=$(agent_tab "$HEADLESS_AGENT" "$space")
  if [ -z "$engine" ]; then engine=$(agent_tab "$PROMPTER_AGENT" "$space"); fi
  tab=$(tab_named "$space" "$ENGINE_TAB" "$engine")
  if [ -n "$tab" ]; then app do tab.move --id "$tab" --index 3 >/dev/null; fi
}

# Shows the space and its OCTOPILOT tab.
focus_main() {
  app do space.select --id "$1" >/dev/null
  app do tab.select --id "$(await_tab "$1" "$MAIN_TAB" "$(recorded_main_tab)")" >/dev/null
}

# herdr-app's window, when one answers. Without one, the terminals still start through herdr-core
# (hc), and only the window steps are skipped (window_only).
HAVE_WINDOW=0
WINDOW_RC=0
window_status || WINDOW_RC=$?
if [ "$WINDOW_RC" = 0 ]; then HAVE_WINDOW=1; fi
if [ "$TERMINALS" = 1 ] && [ "$HAVE_WINDOW" = 0 ]; then
  echo "open-gui.sh: --terminals needs a herdr-app window on $(uname -n) (its panes);" \
    "$(no_window_note). Nothing is changed." >&2
  exit 1
fi
# The layout is read before anything is changed: a failed read stops the run here.
refresh_layout || {
  echo "open-gui.sh: nothing is changed; check herdr-core on $(uname -n), then run Open Octopilot again." >&2
  exit 1
}
# The space is found before the retirement and the reap, which may end the terminals that prove it.
# A bare shell proves it too (find_labelled): after a reboot the restored shells are all there is.
known_space=$(existing_space)
# The decisions below read the layout as it is now (a failed read stops the run).
refresh_layout || exit 1
# Dead shells go first: the pre-checks and the records holder must not see them.
for a in "$HEADLESS_AGENT" "$PROMPTER_AGENT" "$CODE_AGENT"; do reap_dead "$a"; done
# Layouts this run cannot build over are refused before anything is ended.
if [ -n "$known_space" ] && [ "$TERMINALS" = 0 ]; then
  old=$(legacy_dashboard "$known_space")
  if [ -n "$old" ]; then
    echo "open-gui.sh: terminal $old is the curses dashboard of the TUI layout;" \
      "close its pane first (two dashboards would run), or use --terminals" >&2
    exit 1
  fi
fi
if [ -n "$known_space" ] && [ "$TERMINALS" = 1 ] && [ -z "$(find_host)" ]; then
  main=$(tab_named "$known_space" "$MAIN_TAB")
  if [ -n "$main" ] && [ -z "$(tab_terminals "$main")" ]; then
    echo "open-gui.sh: the space already has an $MAIN_TAB tab (the GUI layout);" \
      "run without --terminals" >&2
    exit 1
  fi
  if [ -n "$main" ] && [ -z "$(prompter_pane_in "$known_space" "$main")" ]; then
    echo "open-gui.sh: the $MAIN_TAB tab holds no $PROMPTER_AGENT to put the dashboard beside;" \
      "close the tab first" >&2
    exit 1
  fi
fi
retire_orchestrator "$known_space"
# A bare shell still proves the headless's space (find_labelled), before the reap ends it.
host=$(find_labelled "$HEADLESS_AGENT")
if [ -n "$host" ]; then
  located=$(locate "$host")
  if [ -n "$located" ]; then
    IFS=$'\t' read -r space tab pane <<<"$located"
  else
    # Parked by an earlier run: no pane. Its space must still be shown, else
    # octopilot was closed with it and is stopped here.
    space=$(space_of "$host")
    if [ -z "$space" ]; then
      echo "open-gui.sh: the $HEADLESS_AGENT agent ($host) is not in a Herdr space" >&2
      exit 1
    fi
    # Read here, in this shell: a failed read stops the run, it is never a closed space.
    refresh_layout || exit 1
    if space_exists "$space"; then
      tab=""
      pane=""
    else
      echo "open-gui.sh: the space of the $HEADLESS_AGENT agent is closed; stopping" \
        "octopilot and building it again" >&2
      stop_engine
      host=""
      known_space=""
    fi
  fi
fi

if [ -n "$host" ]; then
  # A run that failed after the host was labelled left the records on the holder.
  keep_saved_records "$host"
  if [ "$HAVE_WINDOW" = 1 ] || ! space_named "$space"; then
    window_only name_space "naming the space" name_space "$space"
  fi
  if [ "$TERMINALS" = 1 ]; then
    if [ -n "$(tab_named "$space" "$MAIN_TAB")" ] && [ "$(tab_named "$space" "$MAIN_TAB")" != "$tab" ]; then
      echo "open-gui.sh: the space already has an $MAIN_TAB tab (the GUI layout);" \
        "run without --terminals" >&2
      exit 1
    fi
    parked=$(parked_engine)
    if [ -n "$parked" ]; then
      echo "open-gui.sh: these engine terminals are parked (no pane); show each with" \
        "herdr-app do terminal.keep --terminal <address>:" >&2
      sed 's/^/  /' <<<"$parked" >&2
      exit 1
    fi
    app do tab.rename --id "$tab" --name "$MAIN_TAB" >/dev/null
    if [ -z "$(find_agent "$PROMPTER_AGENT")" ]; then add_prompter_left "$space" "$pane"; fi
    add_code_terminal_tab "$space"
    place_tabs "$space"
    # Best effort: a terminal created a moment ago may not be focusable yet.
    "$APP" do agent.focus --terminal "$host" >/dev/null 2>&1 || true
  else
    old=$(legacy_dashboard "$space")
    if [ -n "$old" ]; then
      echo "open-gui.sh: terminal $old is the curses dashboard of the TUI layout;" \
        "close its pane first (two dashboards would run), or use --terminals" >&2
      exit 1
    fi
    # Without a window the step is kept for one, unless the host is parked (no herdr.space, so no
    # tab of its own) or its tab already has the name.
    if { [ "$HAVE_WINDOW" = 1 ] && [ -n "$pane" ]; } || { [ "$HAVE_WINDOW" = 0 ] \
      && [ -n "$(label_of "$host" herdr.space)" ] && ! tab_is_named "$tab" "$ENGINE_TAB"; }; then
      window_only engine_tab "naming the $ENGINE_TAB tab" app do tab.rename --id "$tab" --name "$ENGINE_TAB" >/dev/null
    fi
    add_engine_agents "$space"
    if [ "$HIDE_ENGINE" = 0 ] && { [ "$HAVE_WINDOW" = 1 ] || engine_in_pane parked; }; then
      window_only show_engine "showing the engine terminals (--show-engine)" show_engine "$space"
    fi
    if [ "$HAVE_WINDOW" = 1 ] || main_tab_missing "$space"; then
      window_only main_tab "the $MAIN_TAB tab" add_main_tab "$space"
    fi
    if [ "$HAVE_WINDOW" = 1 ] || ! kitchen_listed "$space"; then
      window_only kitchen "the $KITCHEN_PANE pane" add_kitchen "$space"
    fi
    add_code_tab "$space"
    # A tab step left above has no tab yet, so the order is left as well.
    if [ "$HAVE_WINDOW" = 1 ] || ! tabs_in_place "$space" || [ "${#SKIPPED_STEPS[@]}" -gt 0 ]; then
      window_only tab_order "the tab order" place_tabs "$space"
    fi
    # Focus is not in the layout, so a windowless run cannot tell it is missing; a window run focuses.
    if [ "$HAVE_WINDOW" = 1 ]; then focus_main "$space"; fi
  fi
  if [ "$TERMINALS" = 0 ] && [ "$HIDE_ENGINE" = 1 ] && { [ "$HAVE_WINDOW" = 1 ] || engine_in_pane shown; }; then
    window_only park_engine "parking the engine terminals" park_engine "$space"
  fi
  record_layout "$space"
  restore_and_tick
  finish "$space"
  exit 0
fi

# No host running: it starts in this checkout's space, or in a new one, and the prompter
# beside it. --terminals starts the curses dashboard as the host. A kept prompter in the
# host's tab (a retired agent's) gets the host beside it, to its right.
# The space and the tab are decided on a fresh layout: a failed read stops the run before either.
refresh_layout || exit 1
space="$known_space"
tab_name="$ENGINE_TAB"
host_argv=$(headless_argv)
host_name=headless
if [ "$TERMINALS" = 1 ]; then
  tab_name="$MAIN_TAB"
  host_argv=$(argv_json env "${envs[@]}" bash "$DIR/dashboard.sh")
  host_name=dashboard
fi
root=""
if [ "$TERMINALS" = 0 ] && [ "$HAVE_WINDOW" = 0 ] && { [ -z "$space" ] || space_pending "$space"; }; then
  # No window: the space is built from its labels (a labels-only one keeps its id), and the host
  # is shown in a tab of its own, which keeps the space listed.
  if [ -z "$space" ]; then space=$(new_space_id); fi
  host=$(start_space_host "$space")
  # The engine tab is named only by a window: the step is kept for a run with one.
  SKIPPED_STEPS+=(engine_tab)
  if ! await_program "$host"; then
    echo "open-gui.sh: the $HEADLESS_AGENT terminal ($host) is still in its shell; the chat and kitchen may not be recorded" >&2
  fi
elif [ -n "$space" ] && [ "$TERMINALS" = 0 ]; then
  # Hidden in the space, as the other engine terminals are: no window needed.
  host=$(add_host "$space" "" down "$host_argv" "$host_name")
  if ! await_program "$host"; then
    echo "open-gui.sh: the $HEADLESS_AGENT terminal ($host) is still in its shell; the chat and kitchen may not be recorded" >&2
  fi
else
  beside=""
  if [ -n "$space" ]; then beside=$(prompter_pane_in "$space" "$(tab_named "$space" "$tab_name")"); fi
  if [ -n "$beside" ]; then
    host=$(add_host "$space" "$beside" right "$host_argv" "$host_name")
  elif [ -n "$space" ]; then
    created=$(app do tab.new --space "$space" --name "$tab_name" --argv "$host_argv" --focus false)
    host=$(jq -r '.terminal' <<<"$created")
    name_agent "$host" "$HEADLESS_AGENT"
  else
    created=$(app do space.new --name "$LABEL" --folder "$OCTOPILOT_ORCH_CWD" \
      --tab "$tab_name" --argv "$host_argv" --focus false)
    space=$(jq -r '.space' <<<"$created")
    host=$(jq -r '.terminal' <<<"$created")
    name_agent "$host" "$HEADLESS_AGENT"
  fi
  if ! located=$(await_shown "$host"); then
    echo "open-gui.sh: the new $HEADLESS_AGENT terminal ($host) is not in a Herdr space" >&2
    exit 1
  fi
  root=$(cut -f3 <<<"$located")
fi
if [ "$HAVE_WINDOW" = 1 ] || ! space_named "$space"; then
  window_only name_space "naming the space" name_space "$space"
fi
keep_saved_records "$host"

if [ "$TERMINALS" = 1 ]; then
  app do pane.rename --pane "$root" --name dashboard >/dev/null
  if [ -z "$(find_agent "$PROMPTER_AGENT")" ]; then add_prompter_left "$space" "$root"; fi
  add_code_terminal_tab "$space"
  place_tabs "$space"
  # Best effort: a terminal created a moment ago may not be focusable yet.
  "$APP" do agent.focus --terminal "$host" >/dev/null 2>&1 || true
else
  if [ -n "$root" ]; then
    window_only headless_pane "naming the headless pane" "$APP" do pane.rename --pane "$root" --name headless \
      >/dev/null 2>&1 || true
  fi
  add_prompter_if_missing "$space"
  if [ "$HIDE_ENGINE" = 0 ] && { [ "$HAVE_WINDOW" = 1 ] || engine_in_pane parked; }; then
    window_only show_engine "showing the engine terminals (--show-engine)" show_engine "$space"
  fi
  if [ "$HAVE_WINDOW" = 1 ] || main_tab_missing "$space"; then
    window_only main_tab "the $MAIN_TAB tab" add_main_tab "$space"
  fi
  if [ "$HAVE_WINDOW" = 1 ] || ! kitchen_listed "$space"; then
    window_only kitchen "the $KITCHEN_PANE pane" add_kitchen "$space"
  fi
  add_code_tab "$space"
  if [ "$HAVE_WINDOW" = 1 ] || ! tabs_in_place "$space" || [ "${#SKIPPED_STEPS[@]}" -gt 0 ]; then
    window_only tab_order "the tab order" place_tabs "$space"
  fi
  if [ "$HAVE_WINDOW" = 1 ]; then focus_main "$space"; fi
fi
if [ "$TERMINALS" = 0 ] && [ "$HIDE_ENGINE" = 1 ] && { [ "$HAVE_WINDOW" = 1 ] || engine_in_pane shown; }; then
  window_only park_engine "parking the engine terminals" park_engine "$space"
fi
record_layout "$space"
restore_and_tick
finish "$space"
