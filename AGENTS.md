# Octopilot (code changes)

You are changing Octopilot, the code in this repo. Its root is the checkout installed
on this machine (the dotfiles clone it to `~/src/octopilot`).

## What it is

Octopilot drives Claude worktree sessions from GitHub issues and PRs across the
repos in `HOME_REPOS` and `CLONE_ROOTS`. The engine (`engine.py`, run by the
dashboard as `scan.py tick` and `scan.py drain`) reads a table built from GitHub
(PR state, CI) and from the herdr agents, and acts on its rows. It also acts on the
user's requests: `go N` under "Pick next" spawns a worker, and `no`, re-review,
investigate, `tell`, `grant` and the rest are queued the same way. At most `MAX_ACTIVE`
agents work at once: whatever would start or wake one beyond that waits for a slot, and
a pause holds it all (`herdr/README.md`, Slots). A worker is a claude in its own
git worktree, in a tab of the Octopilot space or workspace (`herdr/README.md`,
Worker tabs), named `ap-<repo>-<number>`. It implements an issue or fixes a PR, then
the review-fix loop runs. When a PR merges, the engine cleans up. An issue too large for one
worker is started as an epic (`epic <key>`): its orchestrator session proposes child sessions,
the user approves them, and the engine starts each one in its own slot and brings the
orchestrator their news (`herdr/README.md`, Epics). Each epic has a chat of its own (`p` on
its card), where the user reads and approves its plan and the engine posts its notices. A
review of someone else's PR is only drafted: it waits in Needs you (`PUBLISH`) until the user
publishes it, and a requested review starts by itself (`herdr/README.md`, Reviews).

The user watches the dashboard (TUI or GUI) and talks to a prompter chat. Both
queue their commands for the engine, and agent reports are recorded on the item and
shown on the cards, the kitchen and in notifications. The GUI has one Octopilot space per
group (a folder of clones), opened with `herdr/open-gui.sh <folder>`. Its tabs are OCTOPILOT
(kitchen, chat, dashboard) and, only for a group with `OCTOPILOT_CODE_TAB=1` (the vocdoni one),
"Octopilot (code changes)", a claude started in this checkout for changing this code. A third
tab, "engine" (the prompter and the headless dashboard, which hosts the engine), is hidden (in
no tab) unless the launcher runs with `--show-engine` (see `herdr/README.md`). The TUI's
Octopilot workspace has the first two. Worker tabs open in either, after them.

The GUI is native mods over the same Python backend. The decisions stay in
`scan.py` and `dashboard.py`; the mods only render `view.json` and send actions
(`dashboard.sh --action`). `herdr-app/CONTRACT.md` is that contract: the
`view.json` shape, the actions and the remote-space rules.

## Install and parallel work

`./install.sh` (see `README.md`) links the herdr plugin `elboletaire.octopilot`
(`herdr/`), runs `herdr-app/install.sh` when herdr-app is installed, and moves PR
Autopilot's state over once. Nothing else is written: the Claude plugin is loaded
through `CLAUDE_CODE_PLUGIN_DIRS` (settings.json, set by the dotfiles), and the herdr
keys are bound by the dotfiles' herdr config, not here. The code, the mods and the
prompts never hard-code the live checkout: it is the plugin dir that settings.json
loads (`scan.sh installed-dir`). `OCTOPILOT_DIR` names the checkout a process runs
from (Octopilot sets it per process), and the launcher falls back to `~/src/octopilot`
when it is unset.

Parallel work uses a git worktree in this repo, under `.worktrees/` (git-ignored),
branched from a fresh `origin/main`:

```sh
git fetch origin
git worktree add --no-track -b feat/x .worktrees/feat-x origin/main
```

## Main pieces

- `scan.py`: the state. Scans GitHub and agent state, keeps `state.json`
  and `events.jsonl`, and holds the subcommands (`tick`, `drain`, `request`,
  `speech`, `chat`, `chat-send`, `plugin-settings`, ...). `scan` and `refresh` are
  aliases of `tick`.
- `engine.py`: the engine, run by `scan.py tick` (the rows: MERGED, RESTACK, REVIEW,
  BOOTING, FEEDBACK, REBASE) and `scan.py drain` (the queued requests and sends). Every
  start and every send that wakes an agent takes one of the `MAX_ACTIVE` slots or waits for
  it (`busy_items`, `slots_in_use`, `_wake_block`, `work_queue`), and waits while paused. Behind
  `OCTOPILOT_ENGINE` (`on` by default; `plan` logs the row actions without acting; `off`
  acts on nothing).
- `epic.py`: an epic's record (`item["epic"]`): its child sessions, their states and the news
  for its orchestrator. Pure, used by `engine.py` (the requests `epic`, `approve`, `/child` and
  `/start`, and `_epic_step`) and by `dashboard.py` (the epic card).
- `naming.py`: the branch and session-title names for a spawn, by heuristic.
- `tests/`: the unit tests. `fake.py` fakes GitHub, herdr and git for them; `frame.sh`
  prints the TUI frame for the visual checks.
- `scan.sh`: wrapper. Sources `config.sh`, exports it, then runs `scan.py`.
  `scan.sh doorbell` only prints a stop notice for a leftover orchestrator's Monitor.
- `dashboard.py`, `dashboard.sh`: the TUI (default), `--once` (one frame),
  `--headless` (the loops, writing `view.json`) and `--action <id>`. Run by `uv`.
- `config.sh`: repos, clone roots, models, limits. Each value can be overridden
  by an environment variable.
- `prompts/`: the worker and loop prompts (`work.md`, `review-fix.md`, `rebase.md`,
  `investigate.md`, ...), with shared fragments in `prompts/shared/`. An epic's are `epic.md`
  (the orchestrator), `epic-news.md`, `message-epic.md` and `shared/epic-child.md` (added to a
  child's `work.md`).
- `plugin/`: the Claude plugin, loaded through `CLAUDE_CODE_PLUGIN_DIRS`. The skills
  `prompter` (the user's chat) and `epic-chat` (the chat of one epic), and `hooks/` (the
  takoyaki kitchen feed, scene and band, in TS/TSX).
- `herdr/`: the herdr TUI plugin `elboletaire.octopilot` (`open.sh`, `open-gui.sh`,
  `herdr-plugin.toml`, `README.md`).
- `herdr-app/`: the GUI mods (`mods/octopilot-{dashboard,kitchen,chat,launcher}`),
  `install.sh` (links the mods and the `programs.json` entry) and `CONTRACT.md`.

## Testing safely

- **`OCTOPILOT_ENGINE=on` acts on what the scratch state holds.** A
  scratch state that carries real sessions makes `on` clean up real worktrees
  and send real prompts. Use fakes (`tests/fake.py`) or an empty state.
- **Never test against the live state.** `~/.local/state/octopilot` and each
  `~/.local/state/octopilot-groups/*` are running octopilots. Set `OCTOPILOT_STATE_DIR` to a
  scratch directory outside them (a checkout other than the live one refuses them), and narrow
  the scan with `HOME_REPOS`, `PR_OWNERS`, `ISSUE_ORGS` and `CLONE_ROOTS`. Do not start the
  engine or spawn workers on the live checkout to try a change. Dashboard
  loops (`--headless`, the TUI) started from the live checkout save to the live
  state through `tick`, so never run them there without `OCTOPILOT_STATE_DIR`. A
  scratch-state tick still makes read-only `gh search prs` queries, one per
  owner in `PR_OWNERS` (empty derives them from the cloned repos and
  `HOME_REPOS`, and nothing derived searches no PRs); only `PR_OWNERS=*` searches the whole
  real account. `ISSUE_ORGS` narrows the issue search. `scan.py` and `dashboard.py`
  read `STATE_FILE`, which defaults to `$OCTOPILOT_STATE_DIR/state.json` (else
  `$XDG_STATE_HOME/octopilot/state.json`); scan.sh and dashboard.sh set it from
  `config.sh`, so when you import them directly, set `OCTOPILOT_STATE_DIR` (or
  `STATE_FILE=<scratch>/state.json`) first.
- **Unit tests**: `python3 -m unittest discover -s tests -v` from the repo root. The
  dashboard tests are skipped when `rich` is not installed; this runs them all:
  `uv run --no-project --with 'rich>=13.7' --python 3.12 python -m unittest discover -s tests`.
- **Portability**: the shell scripts must run on bash 3.2 with BSD tools (macOS) as well
  as on bash 5 with GNU tools (Linux): no bash 4 features (`declare -A`, `mapfile`,
  `[[ -v ]]`) and no GNU-only tools or flags (`flock`, `realpath -m`, `stat -c`, `/proc`).
  `tests/test_portable_shell.py` fails on a line that uses one. `scan.py` and the modules
  it imports run on the system `python3`, so keep them compatible with Python 3.9.
- **GUI test space**: `open-gui.sh` refuses without `OCTOPILOT_STATE_DIR`. Run it
  from your worktree, then close the test space with
  `herdr-app do space.close --id <space> --confirmed true`. A space built with no window
  is closed by `hc kill` on its labelled terminals instead, in an isolated core
  (`HC_SESSION=octo-test HERDR_APP_HOME=<empty dir>`). The `herdr/README.md` has the full recipe.
- **Mods**: `node --test test/*.mjs` in the mod's directory. `herdr-app check <mod>`
  loads the mod and exits 1 on load or render errors (it does not check layout or
  paint). It draws the dashboard with no view, so after a change to its cards or header run
  `herdr-app/render-check.sh`, which draws every card of the board fixture. `herdr-app types <mod>` writes `gpui-kit.d.ts` into the mod folder (git-ignored);
  run it on a copy outside the repo (for example under `/tmp`) to keep that file out
  of the worktree.
- **TUI changes**: `tests/frame.sh` prints the `dashboard.sh --once` frame for a
  fixed scratch state; capture it before and after the change, and diff them. A
  change that is not meant to alter the frame must give byte-identical output.
- **Plugin**: `plugin/tests/kitchen.test.tsx` covers the kitchen's feed and scene. Run it with
  `claude plugin test plugin` from the repo root.

Keep the changes within the request. Update `herdr/README.md` or
`herdr-app/CONTRACT.md` when behaviour they describe changes.
