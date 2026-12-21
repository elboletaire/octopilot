# Octopilot

An engine for coding agents. It reads the GitHub issues and PRs of your repos,
proposes the next work, and spawns a Claude in its own git worktree for each one,
as a tab of the Octopilot space (GUI) or workspace (TUI): it implements an issue or
fixes a PR, runs the review-fix loop, and cleans up when the PR merges. You watch a
live dashboard (a herdr TUI, or herdr-app mods) and talk to the engine through a
prompter. A worker can ask the engine too: it queues its own `remove`, a `/handoff` to
a new session, or an `/investigate`, with `scan.sh request --from` (see
[`herdr/README.md`](herdr/README.md)).

## Requirements

- Linux or macOS, with `bash` 3.2 or newer
- [herdr](https://herdr.dev), the terminal workspace manager that hosts the agents
- herdr-app (optional): the GUI front end. It needs `hc`, herdr-core's CLI, on PATH
  or in `~/.local/bin`; where only `herdr-core` is installed, link it:
  `ln -s <path to herdr-core> ~/.local/bin/hc`
- `python3` 3.9 or newer for the scripts, and [`uv`](https://docs.astral.sh/uv/),
  which runs the dashboard with its own Python and deps (`rich`)
- `git`, `gh`, `jq`, `uuidgen` and `sha1sum`, which the scripts and the GUI launcher call

## Install

```sh
git clone <this repo> ~/src/octopilot
cd ~/src/octopilot
./install.sh
```

`install.sh` links the herdr plugin `elboletaire.octopilot` (when a herdr server
runs), installs the herdr-app mods (when `herdr-app` is on PATH) and moves
PR Autopilot's state from `${XDG_STATE_HOME:-~/.local/state}/pr-autopilot` to
`.../octopilot` once. It is safe to rerun.
`./install.sh --help` lists that.

`OCTOPILOT_DIR` is where octopilot is installed on this machine, which the launcher
reads (default `~/src/octopilot`). Set it only when the checkout lives elsewhere.
Each Octopilot process sets it to the checkout it runs from, so a worktree's sessions
use their own code. The live checkout is the one whose plugin settings.json loads
(`scan.sh installed-dir`).

### Claude plugin

The prompter's skill and the takoyaki band in its claude are a Claude Code plugin,
loaded through `CLAUDE_CODE_PLUGIN_DIRS`. Point it at the plugin
folder of your checkout, for example in `~/.claude/settings.json`:

```json
{
  "env": {
    "CLAUDE_CODE_PLUGIN_DIRS": "~/src/octopilot/plugin"
  }
}
```

Use the path of your clone. Several plugin dirs are separated by `:`.

## Layout

- `engine.py`: the engine (planner and executor), run by `scan.py tick` and `drain`
- `scan.py`, `scan.sh`: the state, and its wrapper
- `dashboard.py`, `dashboard.sh`: the TUI (and `--headless`, which writes `view.json`)
- `config.sh`: repos, clone roots, models and limits. Precedence, lowest first: its defaults,
  the group's values (a `group` record in the state dir names its folder, whose
  `.octopilot.sh` sets the rest), then the environment, which always wins. A group
  folder's path can't contain spaces (CLONE_ROOTS is space-separated). HOME_REPOS takes
  GitHub slugs or clone folders; a folder anywhere on disk joins the group, and its
  remote gives the slug. A group is named by its folder's basename, or by
  `OCTOPILOT_NAME` in its `.octopilot.sh` (the space, the state dir and the picker use
  it), for example:

  ```sh
  # OCTOPILOT_NAME=personal   # the group's name, instead of the folder's basename
  ```

  A name is a plain name: no `/`, no leading `.`, no control characters, no leading or trailing
  spaces. Two folders can't share a name, and a
  folder whose name changes is refused until its state dir is moved: close Octopilot,
  then `mv octopilot-groups/<old> octopilot-groups/<new>`, then re-run `herdr-app/install.sh`
  and remove the `octopilot-<old>` entry from programs.json by hand (install.sh keeps it,
  as it is not ours any more)
- Migrating the existing Octopilot to a group: write `<folder>/.octopilot.sh` with the
  group's settings, run `scan.sh adopt-legacy-state <folder>`, then open it with the
  launcher (`herdr/open-gui.sh <folder>`). The command adopts the legacy state dir
  (`~/.local/state/octopilot`) in place: it writes the `group` record there and links
  `octopilot-groups/<name>` to it, so nothing moves and running sessions keep their
  state dir. It refuses while a tick or drain holds the engine locks, when the
  folder has no parsable `.octopilot.sh`, and when the legacy dir already has a
  `group` record, is a symlink, or the target name is taken. The running Octopilot
  keeps its old scope until its headless engine restarts.
- `prompts/`: the worker and loop prompts
- `plugin/`: the Claude plugin (skills and the takoyaki hooks)
- `herdr/`: the herdr TUI plugin, and `open-gui.sh` for the herdr-app space
- `herdr-app/`: the herdr-app mods and their installer

[`AGENTS.md`](AGENTS.md) is the guide for changing the code, and
[`herdr/README.md`](herdr/README.md) and [`herdr-app/CONTRACT.md`](herdr-app/CONTRACT.md)
describe the herdr layout and the GUI contract.

## License

Apache-2.0, see [LICENSE](LICENSE).
