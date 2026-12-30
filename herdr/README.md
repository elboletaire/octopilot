# Octopilot in herdr

A herdr plugin that gives octopilot a home: an **Octopilot** workspace with the
prompter on the left and the live dashboard (`../dashboard.sh`) on the right.
The dashboard updates by itself, and the engine acts on the table without anyone
asking it to.

Every work session is a tab on its worktree, in the Octopilot space (herdr-app) or
workspace (herdr TUI), with a claude agent named `ap-<repo>-<number>` (see Worker
tabs). The engine is not an agent: the dashboard runs it as `scan.py tick` and
`scan.py drain`.

The prompter and the code agent start on `MODEL_PROMPTER` and `MODEL_CODE` (config.sh, passed
to claude as `--model`), in both the TUI and the GUI launcher, not on the global default; a running
one keeps its model.

## Worker tabs

`WORKER_HOST` (config.sh) picks where a worker opens. The engine reads config.sh on every run, so
an edited value (this one, a `MODEL_*`, a limit) applies to the next spawn. A value given in the
environment instead is fixed when the headless starts, and the dashboard's own numbers change on
its restart:

- `tab` (the default): a tab of the Octopilot space or workspace. `scan.sh host-space`
  prints the one it uses: the GUI's space where the headless, the code agent or the
  prompter runs, or the TUI's workspace labelled `Octopilot`, else the prompter's. It prints
  nothing with `space`, so a session brought back then opens as a space of its own.
- `space`: a space or workspace of its own, as before. Sessions already open keep theirs. A
  labels-only space (its terminals are labelled `herdr.space` and `herdr.tab`, and no window has
  adopted it yet) counts as open, window or not, as the Octopilot space does.

Without an Octopilot space or workspace (the launcher has not run), the worker opens as
a space or workspace of its own, and the spawn prints `NOTE:` saying so. A remote
Octopilot space (see `CONTRACT.md`) is not used: workers open on this computer.

Worker terminals start with `hc run --bg --no-parent --keep` (no parent, so they outlive
the process that spawned them), labelled `herdr.space`, `herdr.tab` and `octopilot.agent` from
their start. Octopilot picks the space and tab ids itself (`sp<hex>`, `tb<hex>`), so no
herdr-app window is needed to start a worker. Each terminal runs claude through the login shell
and keeps a shell once claude exits (`"$@"; exec "$0" -i`), as herdr-app's tab.new did: the
tab stays, and restore-sessions reopens its bare shell.

With a herdr-app window, the tab is named and settled right after its start, before the
agent is started; without one, nothing is named or settled, and herdr shows the tab's number
instead of its title. A space spawned with no window has no name (herdr-core lists it with name
null) until a run with a window names it.

`SETTLE_WORKER_TABS` (with a window only; herdr has no settle, read at the same start as `WORKER_HOST`)
settles each new worker tab at spawn: herdr-app's `tab.settle` takes it out of the lists, still running. It comes back
when you open it from the dashboard (`⏎`) or when its agent needs you. `0`
leaves the tab shown.

With a window, a tab is named by its item's title. A title that is one of the launcher's tab names
(`OCTOPILOT`, `engine`, `Octopilot (code changes)`, in any case) gets the agent's name
after it: `engine (ap-<repo>-<number>)`.

> In the GUI, closing the Octopilot space or rebooting keeps the items. The next Open
> Octopilot resumes the prompter and the code agent, and restores every worker with its
> conversation (`restore-sessions`, below), once the space is there (the launcher builds it with
> or without a window, see GUI). Then the first tick decides each card's status: a merged PR
> is cleaned up, and so on. A worker that was cut off at work is told to continue (below). A worker tab you close yourself while Octopilot runs is still
> dropped: its item shows `GONE` and is untracked, freeing its slot. To end one worker, use `z`
> or `del` on its row. In the TUI,
> closing the Octopilot workspace or rebooting still ends its worker tabs: their items show
> `GONE` and are untracked (worktrees kept).
> While the GUI's Octopilot space is closed and its engine hidden (the default), the
> ticks and drains do nothing and the rows stay as they are.

A tab closed by hand does not end its session when its agent is live in another open
tab or space (not held by another item; a tab is preferred): the session follows the
agent there (re-homed), and the row stays. An agent herdr-app parked (`terminal.park`: its terminal is labelled with the agent's name,
no open tab holds it, its claude still runs) keeps its item tracked: `WORKING` with its
terminal's address and the `terminal.keep` command to show it, and no prompt is sent until then
(feedback waits; new feedback on a parked PR is counted in the row, not sent or marked). A card you held with `d` stays On hold; a parked PR that closed is
`CLOSED`. Cleanup and detach (`z`) end the parked terminal (`hc kill`) first, and cleanup keeps the item
tracked when the kill fails. Only an agent that is gone shows `GONE`.

**After a reboot or a closed space.** `scan.sh restore-sessions` reopens each tracked herdr-app
worker: a tab of the Octopilot space (a space of its own with `WORKER_HOST=space`) on its
worktree, resuming its claude conversation (`--resume` when its transcript exists, else
`--continue` in the worktree). An item whose agent is live or parked elsewhere is skipped, as is a
TUI item (restore it by hand, see the prompter skill's "Reversing a detach" section) and one whose
worktree is missing (an item tracked by hand with `track` has none on record: the tick takes its
session's checkout, and so does the restore). A tab whose terminals are all bare shells keeps its
name, place and session:
its claude is started in that same tab, and the shells end only once it has started (a failed start
leaves the shells and the item as they were). The launcher runs it under the engine's locks, so a
shell of any age is bare; run by hand, one up for 30 s or more is. A space of its own
(`WORKER_HOST=space`) whose terminals are all bare shells is still ended, closed and reopened. One
running anything else is left alone. A session another claude has open is not
resumed: that worker starts fresh, apart from it, and its line says so. Only `session`, `space`, `backend`, `claude_session` and `restored_at` (the time of the restore) change on an
item. It is refused when herdr-core does not answer or no Octopilot space is open. It takes the
state lock per item and never `tick.lock` or `exec.lock`: the launcher holds those while it runs it.
Afterwards, with herdr-app up, each worker tab still under Herdr's number (a tab opened with no
window gets one) is renamed to its item's label; a refusal is noted and the run still succeeds.
Open Octopilot runs it on every successful run, once the space and its tabs are in place; then it
releases the locks and requests a tick. A refusal is warned about and the run still succeeds.

**Sessions cut off by a restart.** A restart ends what a session had running: its background
commands, its subagents and the turn it was in. A minute or more after the restore, once the
session's agent is idle, the engine reads its transcript, once. The session was cut off when claude
noted, as it resumed, background work that did not finish, or when its last turn before the restore
never ended (a turn you interrupted has ended). It then gets the `resume` prompt
(`prompts/resume.md`): check what was left unfinished and carry on. The prompt is queued, so it
waits for a slot and for a pause to end (see Slots), and it counts no review round. Until it goes
out the card says `cut off by the restart: waits to continue`. The orchestrator of the session's
epic gets the news. It is dropped when another prompt reaches the session first.

Nothing is sent to a session that has ended a turn since the restore, that waits for you (ready, a
review to publish, capped, blocked, asking you), that is done, or that gets a prompt from the engine
anyway (REVIEW, BOOTING, FEEDBACK, REBASE). A card you hold is checked when the hold lifts, if that
is within a day. The prompter, the epic chats and the code agent are never sent it.

**Upgrading.** Sessions already in their own spaces or workspaces keep working; there is
nothing to migrate. Both id shapes are read: tabs as `tb…` (GUI) or `w…:t…` (TUI), spaces
and workspaces as `sp…` or `w…`.

**Rolling back** past this step: first detach or finish the tab sessions (`z`, or `del`
once their work is merged), or set `WORKER_HOST=space` and let the tab sessions drain.
Older code cannot handle tab ids.

## Setup

`./install.sh` (this repo) links the plugin when herdr is installed. By hand:

```sh
herdr plugin link ~/src/octopilot/herdr
```

Its actions are bound by the dotfiles' herdr config, `config/herdr/config.toml` there (linked
to `~/.config/herdr/config.toml` by the dotfiles' installer), not by this repo:

```toml
[[keys.command]]
key = "prefix+shift+a"          # build or focus the Octopilot workspace
type = "plugin_action"
command = "elboletaire.octopilot.open"

[[keys.command]]
key = "prefix+a"                # the dashboard over whatever you are doing
type = "plugin_action"
command = "elboletaire.octopilot.peek"
```

The workspace has two tabs: **OCTOPILOT**, described below, and **Octopilot
(code changes)**, a claude started in this checkout for changing octopilot itself
(`octopilot-code`). In OCTOPILOT, the dashboard pane is titled
`dashboard`.

`open` starts the **prompter** as a fresh claude in `OCTOPILOT_ORCH_CWD` (`~/src`),
running `/octopilot:prompter`, in a pane on the left, with the **dashboard** beside
it. Type in the prompter: it answers from octopilot's state and queues your commands
for the engine. The dashboard's keys are queued for the engine too, so nothing is
ever typed into a pane you are writing in. On an existing workspace, `open` adds
whichever of the prompter and the code-changes tab is missing, and names the first
tab OCTOPILOT. A retired `octopilot` agent still running there is left alone, and
`open` says so: close its pane.

Show octopilot's state on each worker's row in the herdr sidebar (the
dashboard publishes these tokens; they expire ten minutes after it stops):

```toml
[ui]
agent_panel_sort = "priority"   # blocked and finished agents first
status_indicators = "symbols"
sidebar_width = 34

[ui.sidebar.agents]
rows = [["state_icon", "workspace", "tab"],
        ["$ap_kind", "$ap_pr", "$ap_rounds", "$ap_ci"],
        ["$ap_note"]]
```

`tab` shows each worker's tab name beside its workspace.

Notifications: the dashboard sends a desktop notification (`osascript` on macOS, else
`notify-send`; none when neither is installed) when
an item enters 🔴 Needs you -- once per item and reason, never on repeats --
and the engine and its agents send none of their own. It is sent on the machine
that runs Octopilot: a remote space viewed from another computer notifies there,
not where you are. Keep herdr's own
per-turn notifications inside herdr so they do not drown it out:

```toml
[ui.toast]
delivery = "herdr"   # in-app toasts only; "off" silences them entirely

[ui.sound.agents]
claude = "off"       # no state-change sounds from Claude agents (all of them)
```

The dashboard also runs outside herdr: `~/src/octopilot/dashboard.sh`.
It needs `uv` (which provides `rich`); there is nothing else to install.

The takoyaki band in the prompter's claude (`plugin/hooks/register.tsx`) follows the
engine: it is busy while the engine acts (`header.engine.state` is `acting`), and
falls back to the prompter's own turns when there is no fresh view.

## GUI (herdr-app)

`herdr/open-gui.sh [<group folder>]` builds Octopilot in the Herdr app (`herdr-app`, its
terminals run in herdr-core) as one space per group: the OCTOPILOT tab, the code tab with
`OCTOPILOT_CODE_TAB=1` (off by default), and the engine tab third with `--show-engine`:

| Tab | Holds |
|---|---|
| **OCTOPILOT** | the `octopilot-kitchen` mod, a pane 300 px tall, on the left, over the `octopilot-chat` mod (the prompter as a chat, its input at the bottom); on the right the `octopilot-dashboard` mod (the table below), full height (`props`: `dir`, `state_dir`; its pane is named by `pane.rename`, the mod reads no name) |
| **Octopilot (code changes)** | with `OCTOPILOT_CODE_TAB=1` only: the code agent's own claude (`octopilot-code`, a claude started in this checkout, an hc terminal that is never parked) |
| **engine** | the prompter (`octopilot-prompter`, `/octopilot:prompter`) and `dashboard.sh --headless` (`octopilot-headless`, the engine's host: it runs `scan.py tick` and `drain`), each an hc terminal. Hidden (in no tab) by default; `--show-engine` shows them in a third tab (see below) |

Every GUI run keeps OCTOPILOT, code and (when shown) engine at tabs 1-3 in that order (`place_tabs`), so
worker tabs opened later land after them. The `--terminals` layout keeps OCTOPILOT and the code tab
in the same order.

**Groups.** One Octopilot per folder (a folder of clones, e.g. `~/src/projects`), all from
this checkout. HOME_REPOS takes GitHub slugs or clone folders; a folder anywhere on disk
joins the group, and its remote gives the slug. The group's name is the folder's basename,
or `OCTOPILOT_NAME` from the folder's `.octopilot.sh` (`OCTOPILOT_NAME=personal` makes it
`personal`, whatever the folder is called; a name with `/`, a leading `.`, a control character
or leading or trailing spaces is refused).
The name gives the space, the state dir `${XDG_STATE_HOME:-~/.local/state}/octopilot-groups/<name>/`,
the picker label and the install's `octopilot-<name>` entry. The state dir holds
a `group` file (`folder=<realpath>`) and the `last-open` stamp each run touches. A name
another folder already has is refused, with a hint to set `OCTOPILOT_NAME` to another name
(or to set `OCTOPILOT_STATE_DIR` for it). A folder whose `OCTOPILOT_NAME` changed while
another group still records it is refused too: close Octopilot and move
`octopilot-groups/<old>` to `octopilot-groups/<new>`, then re-run `herdr-app/install.sh` and
remove the `octopilot-<old>` entry from programs.json by hand (nothing is moved or removed for
you). The
legacy state dir `octopilot` may be symlinked as `octopilot-groups/<name>`: states are
compared by realpath. With no folder on a terminal, the launcher shows a numbered picker
of the known groups, most recently opened first, and a last option to type a folder.
Without a terminal it prints the usage and the known groups and exits 2.
`OCTOPILOT_STATE_DIR` names the state dir itself (a scratch state for tests): with a
folder it is recorded with that folder when it has no record, and it refuses a record of
another folder.

The space is named `Octopilot <group>` (`LABEL`, plain `Octopilot` without a folder):
`space.new` does not keep the name it
is given here, so the run calls `space.rename` when the space is not named so (best
effort: a refusal is warned about). A remote herdr-app lists a new terminal or tab a moment
after it is made, so the run waits up to 15 s for each one it locates, and retries
`terminal.keep` for as long while it answers "no running terminal" or "no tab" (the
restored worker tabs' rename and settle do the same in `scan.py`).

**Labels.** Every launcher terminal (headless, prompter, code agent) carries
`octopilot.dir=<checkout>` and `octopilot.state=<state dir>`. A terminal is this launcher's
("mine") when both match this run; a terminal with the dir but no `octopilot.state` is the
legacy state dir's, and a rerun adopts it by adding the label. The mod panes are named by a
hash of the checkout's dir and state dir, so each group's panes are its own. An OCTOPILOT tab
that holds no terminal, whose dashboard names another state dir or an older pane name, is
closed and built again.

The engine is hidden by default. Its two terminals start through hc with an
`octopilot.space` label and no `herdr.space`, so they are in no tab from birth, and
a rerun finds them by their `octopilot.agent` labels. A run parks (`herdr-app do
terminal.park`, a window step) only what it finds shown: an engine terminal an earlier
`--show-engine` run left in a tab, or the first terminal of a brand-new space, which
herdr puts in a tab. Parking takes the pane away, the process keeps running and core
keep is off, so the empty engine tab goes too. A parked headless keeps its space in
an `octopilot.space` label (parking removes `herdr.space`). A parked terminal is
shown with `terminal.peek` (the chef in the kitchen, the chat's Terminal button, the
dashboard's `v` and `a`), which works on it. `--show-engine` shows the engine
terminals (`terminal.keep`: the first takes a tab named `engine`, the others go
beside it) and, as every GUI run does, keeps the engine tab third; a run with it
leaves them shown. A run without it parks them again, also a shown engine.
`--hide-engine` is still accepted and means the default. `--terminals` refuses on a
parked engine and lists the parked terminals, each to show with `herdr-app do
terminal.keep`.

Every run writes its output to `open-gui.log` in its state dir (the group's, or
`$OCTOPILOT_STATE_DIR` when set): the last run, and the one before as `open-gui.log.1`.
A run from the launcher (`--close-launcher`) that fails keeps its pane open: it
prints the error and the log path and waits for Enter. Success closes the pane
as before. This covers `set -e` failures too (the ERR trap names the line when it can).
The log's tee ignores HUP, so a pane closed mid-run still writes the whole log.

A run reads the layout from herdr-core (`scan.sh core-layout`), which needs no herdr-app
window, and finds the Octopilot space there: by a labelled terminal of this checkout, else by its
`octopilot-dashboard` mod pane. A run never starts a window. A layout that the core does not
answer stops the run before it changes anything, and a read that fails later ends the run at once,
with no space, tab or pane created after it.

**Building without a window.** With no space and no window (`herdr-app status` on the machine it
runs on), the run builds the space in herdr-core alone: a new `sp<id>` space, with the headless
in a tab of its own (`tb<id>`), labelled `herdr.space`, `herdr.tab` and `octopilot.space`. A
labels-only space is listed by herdr-core while a terminal carries its `herdr.space` label, and
counts as open for every other step. A run with no window also reads the layout with `--pending`,
so those spaces are seen. The prompter stays hidden and the code agent starts in its own tab, as
with a window. A space whose window closed is stopped and built again here too.

**What needs a window.** Nothing but the window steps needs one. The terminals start through
herdr-core (`hc run`), so the engine, the prompter, the code agent, restore-sessions and the tick
complete on a machine that has no window. The window steps are the mod panes (kitchen, chat,
dashboard), the names and order of the space and its tabs, focus, `--show-engine`, parking, and
closing the launcher's pane. With no window each is skipped with a log line, and its name is
recorded in `$STATE_DIR/layout-pending` (`{"space", "steps"}`); the run ends with a one-line note
of them. A run with a window does the steps of its space and removes that file. Finishing them
from a remote viewer (a "Finish Octopilot layout" palette entry) comes in a later change. Every
run writes `$STATE_DIR/layout.json`, the names, mod props and sizes of the layout it builds, which
the finisher reads. `--close-launcher` without a window ends its own terminal (never the code
agent's). `--terminals` refuses without a window. A worker tab opened with no window shows its
number instead of its title.

Keep one herdr-app window over a machine's layout: two windows managing it at once fight over it,
and the newest document wins. A run also holds the engine's
`tick.lock` and `exec.lock` while it sets the space up and restores the workers, and releases them before it requests a tick: a tick started
meanwhile prints `tick already running` (its `tick.lock`) or `engine busy: ...` (its `exec.lock`),
and a drain prints `engine busy: the drain retries later`. None of them acts while the locks are held.

To recover from the Mac when the Octopilot space is on caprica: run Open Octopilot from a caprica
space in the Mac's window. The palette entry opens its tab on the focused space's machine, so the
run is caprica's, and it completes with caprica's own window closed, as long as the Octopilot space
exists in herdr-core. A space built with no window on caprica has its window steps left in its
`layout-pending`: open herdr-app on caprica's screen and run Open Octopilot there to finish them.

Viewed from another computer (the Octopilot space is on a remote machine, see
`CONTRACT.md`), the mods run their commands and read `view.json` on that machine,
from their `dir` and `state_dir` props, and poll it every 2 s (no folder watch).
Their headers say `· on <machine>`.

Rerunning finds what is there. A headless whose space is closed (its `octopilot.space` label names a
space that is gone) means octopilot was closed with it: its engine terminals of this checkout are
ended, and it is built again, with or without a window. After a core restart the engine is gone, but
the space and its code agent are back: the engine's terminals start again, hidden, labelled with the
space (`octopilot.space`). A windowless first run, and a rerun in a pending space, start the headless
shown in a tab of its own (labelled `herdr.space`), so the space stays listed. An engine terminal not
running its claude (or the headless's uv) is ended and started again. The launcher never ends a
running claude: the code agent's is your own session too. A code agent terminal left as a bare shell
(a reboot, a closed space) gets its claude started again in its tab, and the shells that tab held end
once it has started.

An `octopilot` agent from before the engine (the old messenger) in this checkout is
retired by the next `open-gui.sh` run: its chat and kitchen labels move to the prompter
(or the code agent), its headless and any old curses dashboard are ended, and the
headless starts again. The prompter keeps running: `/clear` it, then run
`/octopilot:prompter`.

The code agent is not an engine terminal: its claude is the terminal of the code
tab, so its pickers and sub-agents are Claude's own, and the engine flags do not
touch it.

A code agent from an earlier run is converted on a rerun. A parked agent (the
previous version's chat tab) is labelled with the space and, if that does not show
it, given a tab with `terminal.keep`; a shown agent is never moved. Only when it is
then alone in a tab of this space does that tab take the name and the old chat tab
go; otherwise the run warns and leaves it. A side panel an earlier run put beside the
agent (its label `octopilot.side=<tab>:<pane>`) is closed when that label names this
tab and `pane.rename` finds the pane, and the label is removed. A tab that holds a
terminal other than the agent's is refused, never closed.

In the `--terminals` layout, the dashboard's `a` peeks the prompter, as the GUI layout does, and the code agent stays a terminal in its
own "Octopilot (code changes)" tab (the TUI layout has no mods).

Every engine terminal starts through the user's interactive shell (`$SHELL -ic
'exec "$@"'`), so the gateway env in `~/.zshrc.local` reaches claude. herdr-app
runs `pane.split` argv as given, so the helpers beside the engine's host are wrapped by
open-gui.sh (`shell_argv`). It uses `exec`, not a keep-shell form: a shell left behind would
keep a dead agent's terminal alive and labelled, and the reruns would never restart it.
Worker terminals are the exception: they start through `$SHELL -ic '"$@"; exec "$0" -i'` and
keep their shell, as herdr-app's tab.new did.

The headless dashboard runs the loops and writes `view.json`; the mods only
render it and send actions. The kitchen is the `octopilot-kitchen` mod, a pane
split down from the chat (`pane.split`), moved above it (`pane.swap`), then sized to 300 px
with `pane.resize` (both only when it is created; a rerun never moves or resizes it).
The run records the chat's pane on the headless (`octopilot.chat=<tab>:<pane>`)
and the kitchen's (`octopilot.kitchen=<tab>:<pane>`). A record counts only when its
tab is this space's OCTOPILOT tab, and a rerun keeps the kitchen while its pane
exists (a `pane.rename` probe), else splits a new one. The
steps are best effort: a failure is warned about and the run goes on. The headless is
waited for (up to 15 s) before a record goes on it, so a record never goes on an empty
address. A missing or stale record is found again on a rerun: the chat and kitchen panes
are the OCTOPILOT tab's mod panes named by this run's pane names (from the layout), so a
tab from an earlier run gets its kitchen without a manual step. Only a tab with no chat
pane at all is left as it is, with a note.

Each claude starts with `claude --session-id <uuid>` and is labelled
`octopilot.session=<uuid>`. The prompter and the code agent resume their last conversation
after a reboot or a closed space: the launcher asks `scan.sh launcher-session <agent>`, which
answers with the session the last tick recorded (state `launcher_sessions`) when its transcript
exists, and starts `claude --resume <uuid>` in its recorded folder (`env -C`), without the
`/octopilot:prompter` prompt (the conversation has it). Without a recorded session, when its
folder is gone, or when a live claude already runs it (`scan.py` checks `~/.claude/sessions`),
it starts fresh, as before. There is no `--continue` fallback: `~/src` is shared with your other sessions.
Its transcript (`~/.claude/projects/*/<uuid>.jsonl`)
is found from the claude in the terminal's foreground, through its
`~/.claude/sessions/<pid>.json` (which follows `/clear`); the label is only the
fallback when no claude runs there. `scan.sh speech --json` reads the
engine's last lines (`header.engine.last`), `scan.sh chat --json [--after <id>]` the prompter's
conversation, and `scan.sh chat-send <text>` / `chat-keys <keys>` type into the
prompter. Under the TUI backend, or with nothing running, they report
`"status": "offline"`.

**Launch and install.** `herdr-app/install.sh` links each
`herdr-app/mods/<name>` into `~/.config/herdr-app/mods/` (a real file or folder
there is refused, never replaced), removes our links whose mod is gone
(links into this checkout's mods whose folder has no `mod.json`; a foreign link is kept;
a folder holding only herdr's generated files is deleted too), and adds an
`octopilot` entry to
`programs.json` that runs `herdr/open-gui.sh --close-launcher` (the group picker),
plus an `octopilot-<name>` entry per group (named "Octopilot <name>", running
`open-gui.sh <folder> --close-launcher`). Rerun `herdr-app/install.sh` after creating a group to get its entry;
a group's entry whose group is gone is removed on the next run. The
`octopilot-launcher` mod's palette entry, "Open Octopilot" (ctrl-shift-p), runs
the same thing in a new tab, which closes again once the space is up. The
palette entry opens `$OCTOPILOT_DIR`, else `~/src/octopilot`, the checkout installed on this machine
(Octopilot's own processes set `OCTOPILOT_DIR` to theirs); `--dir` moves only
the mod symlinks and the `programs.json` entry to another checkout. The launcher
closes its own pane when the space is up (never the tab: the tab goes only with
its last pane). A failed run keeps that pane, with the error (see the GUI section). `./install.sh` (this repo) runs the
installer when `herdr-app` is installed. It does not bind a key: pass `--key`
to bind `ctrl-alt-o` in `keys.json` as well (backed up first, a key bound to
something else is left alone). Other options: `--dry-run`, `--uninstall`
(removes what is ours, recognised by shape). `HERDR_APP_HOME` picks another app
home, as herdr-app does. A `keys.json` you edit stops getting herdr-app's new
default shortcuts on upgrade, which is why the key is opt-in. A rejected
`programs.json` or `keys.json` leaves a `.error` file, which the installer reports.

**No octopilot layout.** Earlier versions wrote `~/.config/herdr-app/layouts/octopilot.json`
(the kitchen as a floating block of every tab). The installer removes it when it is
ours (recognised by that block), on install and on `--uninstall`; when the app shows
it, the app is switched to `main` first. A layout of that name that is not ours is
left alone. `open-gui.sh --no-layout` is accepted and does nothing.

**Fallback.** `open-gui.sh --terminals` builds the TUI-style layout instead:
one OCTOPILOT tab with the prompter on the left of the curses dashboard (the engine's
host, labelled `octopilot-headless`), plus the code-changes tab as a terminal tab. It needs a herdr-app window (its panes) and refuses without one. On a space that already has the GUI
layout it refuses, and a rerun on a space with the curses dashboard of that
layout refuses too, so two dashboard loops never run.

To test it next to a live TUI octopilot, run it from a worktree with a scratch
state dir. Without `OCTOPILOT_STATE_DIR` it refuses, so a worktree never
shares the live `state.json`; so does a state dir that is the legacy dir or one under
`octopilot-groups/` (realpath, a symlink included), even when set, since a claude of the
code-changes tab inherits it. A folder argument still names the group, and the folder is
recorded in the scratch dir. The folder must be a throwaway one: the scratch state records
it, sources its `.octopilot.sh` and derives the PR scope from its clones, so never point it at a
real folder:

```sh
mkdir -p /tmp/octo-gui-test/projects   # a throwaway folder: one test clone in it, no .octopilot.sh
OCTOPILOT_STATE_DIR=~/.local/state/octopilot-gui-test \
HOME_REPOS="<owner/repo>" ISSUE_ORGS="<org>" \
  ~/src/octopilot/.worktrees/<branch>/herdr/open-gui.sh /tmp/octo-gui-test/projects
```

`OCTOPILOT_CODE_TAB=1` adds the code-changes tab (read from the environment or config, default 0). The tests (`python3 -m unittest discover -s tests -v`) run the launcher
with fake herdr-app, hc and scan.sh shims and a scratch state.

`HOME_REPOS`, `PR_OWNERS`, `ISSUE_ORGS` and `CLONE_ROOTS` narrow what the test scans (with no
PR owner derived, no PR is searched; `PR_OWNERS=*` searches the whole account); only
the values you set are passed on, so config.sh's defaults keep applying to
everything else. The launcher only touches this checkout's terminals (matched by their
`octopilot.dir` label, since labels are global): an `octopilot` agent from another
checkout is left as it is. Each terminal also carries `octopilot.state=<state dir>`, so
a group's terminals are its own; scan.py takes a terminal with no `octopilot.state` as the
legacy state dir (`~/.local/state/octopilot`), and only the code agent is found in any
group. Its own sessions (the engine tab, the headless dashboard and the code tab) get
`OCTOPILOT_BACKEND=hc`, `OCTOPILOT_DIR` and `OCTOPILOT_STATE_DIR` from this script. The
workers that scan.py spawns get them from scan.py, so the test is only isolated as far as
that hand-off goes.

Plugins: settings.json's `CLAUDE_CODE_PLUGIN_DIRS` loads the installed
`octopilot` plugin into every session. A worktree's `--plugin-dir` does not
replace it: the installed copy still wins, and the worktree's takoyaki hook
never loads (`claude -p ... --plugin-dir <worktree>/plugin --debug` prints
`octopilot: hooks module not loaded: another plugin of that name loads first`).
Setting the env var in the process does not replace it either, since settings
env overwrites the process env. What works is `--settings`, which open-gui.sh
and the GUI spawns pass: `scan.sh plugin-settings` prints that JSON, with the
worktree's plugin in place of the installed one and the other plugin dirs
kept, or nothing on the live checkout. Checked with `claude --settings
"$(scan.sh plugin-settings)" plugin list --json`: `octopilot@inline` points at
the worktree, and `arxiu-bibliotecaria@inline` and `taller@inline` remain.

Only the GUI spawns carry `OCTOPILOT_DIR`, `OCTOPILOT_STATE_DIR` and the
`--settings` override. A spawned worker carries `OCTOPILOT_KEY`, its item's key, which
`scan.sh request` reads as `--from` when it is set. A TUI worker opened as a workspace
(`WORKER_HOST=space`) gets none of these, so it runs the live scan.sh and plugin, and
it must pass `--from <KEY>` (its prompt has KEY). A TUI tab worker gets the two
variables and `OCTOPILOT_KEY` (`tab create --env`), but not the `--settings` override,
so it loads the installed plugin.

An epic's chat is tried without a window, in an isolated core and a scratch state, never the live
ones. It starts one real claude for one short turn, so set `MODEL_PROMPTER` to a small model:

```sh
S=$(mktemp -d); H=$(mktemp -d)
export OCTOPILOT_STATE_DIR=$S OCTOPILOT_ENGINE=off OCTOPILOT_BACKEND=hc HC_SESSION=octo-test HERDR_APP_HOME=$H
export HOME_REPOS=none/none ISSUE_ORGS=none-org PR_OWNERS=none CLONE_ROOTS=/tmp/octo-empty
```

1. Write `$S/state.json` by hand with one epic item `none/none!1`: two `proposed` sessions and a
   `blocked` report `plan ready: 2 sessions` with its `Order:` and `At the end you:` lines.
2. `./scan.sh epic-chat 'none/none!1'` prints a terminal, and a second run prints the same one.
3. `hc ls --json --label 'octopilot.epic=none/none!1'` lists that one terminal, with its labels
   and no `herdr.space`.
4. After about 30 s, `hc read <terminal>` shows the plan and the question, and `./scan.sh status`
   shows `chat.shown.rev` on the item's `epic`.
5. `./scan.sh epic-chat 'none/none!1' --close`, then `hc ls --json --label octopilot.dir="$PWD"`
   lists nothing.

The popup itself is only seen in a GUI test space.

Close the test space with `herdr-app do space.close --id <space> --confirmed true`. A space built
with no window has no window to close it: end its terminals with `hc kill`, those labelled
`herdr.space=<space>` or `octopilot.space=<space>` (`hc ls --json --label octopilot.space=<space>`).
For such tests, use an isolated core: `HC_SESSION=octo-test HERDR_APP_HOME=<empty dir>`
(`herdr-app status` then exits 2), never the live core.

## Upgrading from the orchestrator

The engine replaces the messenger (the `octopilot` agent). Before switching, clear
the old requests: `scan.sh inbox` lists them, and the engine runs them on its first
drain. Either let them run, or remove the stale `REQUEST` entries from the `inbox`
list of `state.json` while the dashboards are stopped (there is no command for that).

Stage the switch while the orchestrator still runs (layers 1-3): run with
`OCTOPILOT_ENGINE=plan` first, which logs what the engine would do, and
`scan.py drain --plan` shows what a drain would do with each request. Set `on` once
that looks right. Under this layer the orchestrator is retired, so `plan` leaves
nobody acting: deploy with the engine already `on`.

Rerun the launcher right after pulling this layer. Until it runs, the old headless
keeps its code and engine mode: with the engine off nothing drains the requests, and
the old orchestrator's doorbell exits at once.

- **GUI**: run Open Octopilot (or `herdr/open-gui.sh`). When an orchestrator is still
  running, it retires it and restarts the headless. If you closed the orchestrator
  yourself before pulling, nothing restarts the headless: end the old
  `octopilot-headless` terminal first (`hc kill`, or close its tab), then rerun the
  launcher. Then `/clear` the prompter and run `/octopilot:prompter`, and reload the
  mods (or restart herdr-app) so the new mod code reads `view.json`.
- **TUI**: close the old `octopilot` pane (the messenger). Restart the dashboard pane:
  `q`, then reopen it (`prefix+a`). The curses dashboard is the engine's host and keeps
  running the old code until it is restarted. Then `/clear` the prompter and run
  `/octopilot:prompter` in it.

To change `OCTOPILOT_ENGINE` later, end the `octopilot-headless` terminal and then rerun
the launcher (GUI) or reopen the dashboard pane (TUI): a rerun keeps a running headless
as it is, so the mode it started with stays. The TUI dashboard pane is a herdr plugin
pane and takes the herdr server's environment (`open.sh` passes none), so for the TUI
the variable must be set in the shell that starts herdr, and changing it means
restarting the herdr server, not just the pane.

**Rollback.** Previous main with `OCTOPILOT_ENGINE=off` is not enough: the previous
launcher never restarts a running headless, which keeps acting, and it starts a new
messenger. End the `octopilot-headless` terminal first (GUI: `hc kill` it, or close its
tab; TUI: `q` in the dashboard pane). Unset any `OCTOPILOT_ENGINE=on` override (for the
TUI, in the shell that starts herdr, then restart herdr), then rerun the old launcher
(GUI) or reopen the dashboard pane with the old code (TUI). The old launcher may warn
that the prompter pane is not recorded in the tab (`octopilot.chat`): the chat and
kitchen records lived on the killed headless. The existing tab and kitchen stay, and
the warning is harmless.

## What it shows

| Section | Rows |
|---|---|
| 🟡 Running | `WORKING`, and anything spawned since the last GitHub refresh. Also `MERGED`, `RESTACK`, `REVIEW`, `BOOTING`, `FEEDBACK` and `REBASE` with a ⏭ badge (`⏭ cleaning up`, `⏭ sending review`, `⏭ rebasing`, ...) for what the engine does next, or a ⏳ badge (`⏳ waits for a slot, next`, `⏳ waits for a slot, 2 ahead`, `⏳ queued (paused)`) while that waits for a slot (see Slots); a REVIEW, BOOTING, FEEDBACK or REBASE whose agent waits for you is in Needs you instead |
| 🔴 Needs you | `CAPPED` (the round limit is reached: the card says `Round limit reached (3/3)`, why it stopped, and `R reset rounds`), `READY` (`needs a rebase` when the engine does not rebase it by itself, see Rebases), `PUBLISH` (a drafted review waits for you: the card says `review ready`, its verdict and comment count, and `p read & publish`; see Reviews), `STALLED` (the agent went quiet, or ended its turn on a question for you; see Quiet agents below), `CLOSED`, `BLOCKED` (the agent reported blocked, failed or stalled), `engine_error` cards and failed sends, agents waiting on a question, a read-only investigation's `ready` report until acked, and an epic with a plan to approve, a session that needs you or its own `ready` report (see Epics). A card whose need you have answered, the answer waiting for a slot, is in Running instead (see Slots) |
| 💤 On hold | `HOLD`: cards you held with `d` or `hold`, a fix PR waiting on a reviewer (`waiting on review`, or `waiting on re-review` after requested changes; past `RE_REVIEW_QUIET_HOURS` that re-review shows as READY, `re-review overdue`; an approved PR with another reviewer still asked waits too, `waiting on review (<logins>)`, turns READY once nobody else is asked, and is never overdue: remove the request or merge by hand), a comment waiting on its author, a PR its author pushed to after your review and has not re-requested (`PUSHED`, `waiting on re-request`: `e` reviews it anyway), and agents that reported `held` (held by the agent: its own `held` report, which only the agent resumes, by a message: the prompter's `tell`). A hold wakes on approval, draft turned ready, new feedback, a re-request, or a newer blocked, failed, stalled or capped report; a red CI does not wake it. Posts by your own agent are not new feedback: those from your account that start with the contributing skill's line (`This is <model>, working from <you>'s account` or `This is <model> speaking on behalf of <you>`), and its replies inside review threads. A comment or review you write by hand, unsigned, still is, unless it is a reply inside a review thread. Holds keep their tab or workspace, and hold a slot only while their agent is still at work (see Slots). On a review-only stack, a push or a re-request on any layer counts, a layer added since the hold wakes it (`stack grew`), and the stack is done only once every layer is approved by you |
| ✔ Done | `DONE` (finished only), `GONE`, and a read-only investigation's report once acked. A review you approved is DONE; it comes back as a re-review when its author pushes past the approval and re-requests your review (a push alone, or a re-request alone, does not). Not shown by default (the other columns take its width); `D` shows the column |
| ⚪ Pick next | `PROPOSE`. The PRs and issues that are yours to handle: assigned to you, a PR whose review is requested from you, or one you opened that nobody is assigned to. A PR whose review is requested reads `review requested` and starts by itself: `⏭ auto` beside its kind, or `⏸ auto: paused` / `⏸ auto: past 21:00` / `⏸ auto: GitHub refuses` while nothing auto-starts, or `⏸ auto: <reason>` while a refused start waits for its next try (see Reviews). Someone else's draft PR is not listed until it is ready. A row whose `go` waits for a slot shows `⏳ waits for a slot, next` instead. Left out: an issue that an open PR of a home repo closes (the PR is the proposal), and, while an issue is tracked, its sub-issues and your own PRs (opened by or assigned to you) that close it or one of them. The snapshot's `folded` lists each hidden key with the PR or item it went to, and the prompter's `go <key>` still starts one |

**When GitHub refuses.** A read that GitHub refuses (its rate limit) or that fails removes nothing: the
card keeps its place and its last state, marked `◌ 12m old` (`◌ not read yet` when it was never read),
and the header says in red `GitHub refuses reads (rate limit) until 14:30`, or `GitHub reads fail`, and
what shows its last state. The engine does nothing with such a card until it is read again. On a rate
limit no review starts by itself either; your own `go` still does.

**Quiet agents.** An agent-driven item is `STALLED` when its agent is not running and nothing
has come from it (a heartbeat, a report) for `AGENT_STALL_MIN` minutes (config.sh, 35). The card's
note is the last line of the agent's last message, read from its Claude transcript and cut at 160
characters: `last said: …`. It is `agent not reporting` when the item has no transcript or its
end holds no message. An idle agent whose turn ended on a question does not wait for those
minutes: the card is `STALLED` at once, with the note `asked you: …` and the notification "agent
asked you something". That takes all of this: herdr says the agent is idle, the message is the
last thing in its transcript (no tool call and nothing typed after it), its last line ends in
`?`, no prompt was sent to it since the message, and the item is not an
epic. The card goes back to Running when the agent works again. An agent whose background
subagents are still running is working for herdr, so its card stays in Running.

Agent state comes from herdr every 3s, heartbeats, rounds and reports the moment
they are written, and GitHub (PR state, CI) every `DASHBOARD_REFRESH_SECS`
(config.sh, 120s) or right after an event that changes the table. Several open
dashboards share one refresh. GitHub notifications are polled every 60s
(`NOTIFY_POLL_SECS`) and trigger an early refresh. Each GitHub pass runs `scan.py tick`
(`snapshot`, which saves nothing, where the engine may not run), and the engine acts on
the ⏭ rows itself. A GitHub answer is reused while it is younger than its age (100s for a
PR, 300s for a list, 1800s for the heads of stale sessions): a scheduled pass reads only what
is past its age, a refresh after a card's report, merge or your action on it reads that card and the
review-requested searches (`tick --fresh KEY`), and `r` or a notification reads everything (`tick --all`).
The scheduled passes keep their 120 s rhythm through kicks. The tracked PRs' details are read
20 to a GraphQL call (`pr_batches`), and a PR with a list past its page is read by `gh pr view`. While GitHub refuses reads, a pass
makes none until its reset time, or for 300 s when the refusal gives no reset, then tries once.
`OCTOPILOT_ENGINE` picks what it does: `on` (the default,
set in config.sh) acts; `plan` logs the tick's row actions as "would ..." without acting,
and `off` acts on nothing. It is read when open-gui.sh (or the TUI dashboard pane)
starts; to change it, see Upgrading from the orchestrator. The dashboard drains the inbox only under `on`, so under
`plan` and `off` requests wait there (`scan.py drain --plan` prints what a drain would
do). Under `on`, the dashboard runs `scan.py drain` at once on each request it sees, and
at least every 60s (`DRAIN_EVERY`). The `g`/`n`/`i` keys and the prompter's commands are
requests, queued for the engine. The prompter's `go <key> -- <text>` starts an item
with the user's words as its first prompt, and `tell <key> -- <text>` sends them to
its live agent at once (an approval or question gets them when it is free; an idle
agent gets them when a slot is free, see Slots). Words
after `--` are the user's, verbatim. `grant <key>` is `R`; an epic's orchestrator's `grant <key> -- <reason>`
is its own (see Epics). `undecline <key>` puts
a declined item back among the Pick next rows. The prompter's `remove <key>` is the guarded removal:
it deletes the tab and worktree like Del, but is refused while the worktree has
uncommitted files or the branch has commits on no remote (Del forces it).

A tracked stack gains the open PRs chained on top of it. Each GitHub pass adds the open PR
that targets the top layer's branch as a layer, then the one on that PR's branch, and so on;
a layer is not proposed under Pick next. A PR joins only when it has the stack's mode (your
own work, or review only), is not tracked elsewhere and was not declined. Two open PRs on
the top branch are a fork, and nothing is added. Each growth is a `stack-grew` event in
events.jsonl. A review-only stack gets one review round for an added layer you have not
reviewed, once its session is not running (the row says `new layer #N`), within the round
limit: past it the card is `CAPPED`, `the stack grew after the last round`. A stack of your
own PRs grows without a message to its agent: the next prompt the engine sends it (feedback,
a rebase) lists the layers as they are then.

**Reviews.** A review of someone else's PR is drafted, never posted by its agent's own decision. Whatever
started it (`g`, the auto-start below, a re-request, a new stack layer, `e`), the agent registers one
GitHub review per PR with `scan.sh review-draft`, kept under `drafts/` in the state dir. The card then
waits in Needs you as `PUBLISH`: `review ready`, the verdict (`✓ approve` or `± changes`, one line per
layer on a stack), the comment count and the agent's note. The sidebar's `$ap_kind` reads `🔴 review
ready`. You publish it in one of three ways:

- on the board, `p` opens the draft in a reader and `y` there publishes it. The board has no other way.
- in the prompter, `publish <key>`.
- in the item's own session, by typing it (`publish`, `post it`).

The first two queue the request `publish <key>` (an agent may not queue it), and the engine sends the
session the publish prompt, which takes a slot as a `tell` does (see Slots). The agent posts each drafted
file as it is, as your review, and the card reads `publishing`, then `posted, waiting for GitHub`. Once
GitHub shows your review on every drafted commit the draft is cleared (a `published` event) and the item
goes on as after any review. A publish that brought no review within 10 minutes, with its agent idle, reads
`review ready` again.

When a drafted PR got commits since the draft, the card says `↻ PR moved since the draft` and `p read &
update`, and `y` posts nothing: the agent reviews the new commits and registers an updated draft, and the
card comes back to Needs you for you to publish. To change a draft, use the prompter: `tell <key> -- <what
to change>`. To discard it, `del` the card. That does not decline the PR, which goes back to Pick next. An
agent with nothing to post says so instead of drafting, and its card goes to On hold (`no review:
<reason>`); one that ended without either is `STALLED` after `AGENT_STALL_MIN` minutes (`review ended
without a draft`).

A PR whose review is requested from you (GitHub's `review-requested` search, team requests included,
draft PRs left out) starts by itself, with `AUTO_REVIEW=on` (config.sh, the default) and the engine `on`. A `g` on the row
works as on any other. The auto-start comes last, after everything in Slots:

- one start per tick, and only in a tick where nothing waited for a slot and a slot is free beyond those
  the queued requests and prompts take. With no such slot the row keeps `⏭ auto` and starts when it can.
- at most `AUTO_REVIEW_MAX_CONCURRENT` (config.sh, 2) auto-started reviews draft at once.
- none while paused or past `WIND_DOWN_AT`: the row says `⏸ auto: paused` or `⏸ auto: past 21:00`.
  A follow-up review (a re-request, a new stack layer) waits for both too, and for a draft PR to turn
  ready: its card is On hold and says which. `re-review` from the prompter starts it anyway.
- none while GitHub refuses reads for its rate limit: the row says `⏸ auto: GitHub refuses`.
- a start the engine refuses (a stack that forks, a PR it could not read, a spawn that failed) spends
  nothing. The row says `⏸ auto: <reason>`, the reason cut to 40 characters, and the PR is tried again
  10 minutes after the refusal, then 20, then every 30, for as long as it stays requested. The refusal
  is logged when its reason changes, not on every try. A `go` you type is not held by that wait.
- each PR once: its once-guard is spent by a started review (or one settled: given by hand, merged, closed or tracked). Removed
  (`del`) or detached (`z`), it goes back to Pick next without the mark: `g` starts it and `n` declines
  it. This is forgotten 24 h after the PR is neither requested from you nor tracked.

The card of an auto-started review says `auto` until its draft is ready.

**Slots.** At most `MAX_ACTIVE` agents (config.sh, 6) work at once. The header counts them, `3/6
active`, with ` (4 in epics)` for the sessions of epics that hold some, and ` · 2 queued` while work waits
for a slot. A slot is held by:

- an item whose agent is running or asking you something. An agent in error holds none.
- an item whose last prompt is not answered yet (a new session counts from its start). A fix item
  holds it until its agent reports, its row turns STALLED, or its agent is not running and nothing
  has come from it for `AGENT_STALL_MIN` minutes (35). A comment item, whose agent never reports,
  holds it for 90 s; after that only its agent's state counts. A card you hold (`d`, `hold`) counts
  by its agent's state alone.
- a session in one of the registered repos that octopilot did not start (the header's `untracked`),
  while its agent is running or asking.

With no slot free, whatever would start or wake an agent waits, and its card shows the ⏳ badge with
its place. A need you have answered is not waiting for you: a `publish`, a `tell` or a `grant` you asked for on
a card (a PUBLISH, BLOCKED or READY card, say), or a `re-review` you asked for that would be accepted (a comment PR
under the review cap), moves the card to Running while its answer waits for a slot, and back to Needs you only if
the send fails. A `go` that has not started its item answers nothing, and neither does a `re-review` that would be refused. Cards that are asking you a question,
and cards in error, stay in Needs you. The engine's own prompts (feedback, a rebase, epic news, a review) answer
nothing: their card stays in Needs you. Slots are given in this order:

1. `go`, `epic`, `/investigate` and `re-review` requests, in the order they were asked. They wait
   in the inbox, and each is logged once as a `queued` event. The start of an epic's session is a
   `go` among them: the orchestrator and each of its sessions take a slot each (see Epics).
2. Queued prompts, oldest first: a `tell`, a `publish`, a manual rebase, a restack prompt, the prompt that resumes
   an item after `grant`, the prompt that tells a session cut off by a restart to continue.
3. The engine's row actions (REVIEW, BOOTING, FEEDBACK, REBASE), the one waiting longest first. A
   tick leaves a slot free for each request and queued prompt above before it runs any of these.
4. The auto-start of a requested review, when nothing above waited (see Reviews).

These need no slot, so they never wait for one:

- a prompt for an item that already holds a slot: a `tell`, a `publish` or feedback to an agent at work, a
  `re-review` of an item whose agent is at work.
- a `go` or `/investigate` that ends with `(confirmed over cap)`: it starts at once.
- the cleanup of a merged PR, a restack's bookkeeping (its prompt is queued), `remove`, `detach`,
  `hold`, `unhold`, `ack`, `no`, `undecline`, the round reset of `grant`, `pause`, `resume`,
  `/octopilot-code` and a worker's `/handoff`.
- a request the engine refuses (a `go` on an item already tracked, on an investigation or in a repo with
  no local clone, a request a worker may not make) or holds (a `go` past `WIND_DOWN_AT` that was not confirmed): it is answered at once.

A pause starts and wakes no agent: `go`, `epic`, `/investigate`, `/handoff` and `re-review` wait in the
inbox, the row actions and the queued prompts wait, and a `tell` to an idle agent is queued. Their
cards show `⏳ queued (paused)`. A prompt for an agent already at work still goes out, and so does
everything that needs no slot. The count can pass `MAX_ACTIVE` when you prompt agents by hand or
start sessions outside octopilot: nothing is stopped for it.

**Rebases.** GitHub says when one of your own PRs (a fix PR, never one you only review) conflicts
with its base, or is behind a base that requires up-to-date branches. Its card then carries a
`needs rebase` badge, in whatever section it is. Once the PR is otherwise ready to merge (not a
draft, no review owed, checks passing or none), the row turns `REBASE` and the engine sends its
agent the rebase prompt: the agent rebases onto the base, runs the tests and pushes, and the badge
reads `rebasing` until it reports. A stack is rebased as a whole, on its bottom PR's need. The
engine sends one rebase per head: when the agent could not finish it, so the head is the same and
still needs one, the card is READY in Needs you (`needs a rebase`), and so it stays while its agent is
running (the engine waits for the agent to go idle). A merge sends no rebase to the other open PRs; each
waits until it needs one and is ready.

At most `REBASE_MAX_CONCURRENT` rebases run at once (config.sh, 2), so several PRs that fall behind
together do not all run their tests at the same time. A rebase needs one of these rebase slots and one
of the `MAX_ACTIVE` slots (see Slots). The rest wait for a rebase slot, which frees when an
agent reports, its row turns STALLED, or the rebase goes silent: its agent is not running and nothing has
come from it for `AGENT_STALL_MIN` minutes (35), which frees a slot even when the head never moved. A
rebase or a restack prompt waiting for either slot shows `rebase queued`. The restack prompt after a
stack's bottom PR merges takes a rebase slot too. `REBASE_AUTO=off` (config.sh, `on`) stops the automatic rebases: the cards still show
`needs rebase`, and `b` rebases one by hand.

**Epics.** An epic is an issue too large for one session. The prompter's `epic <key>` (or `epic <key>
-- <text>`) starts an orchestrator on it: a session on `MODEL_EPIC` (config.sh) that splits the issue
into sessions and coordinates them, and never commits, pushes or opens a PR. It starts as a `go` does
(a slot, the pause, the wind-down), and only on an open issue. The board has no key for it.

1. The orchestrator reads the issue and proposes one session per piece of work (`/child`). It reports
   `blocked`, and its card goes to Needs you: `plan ready: N sessions`, with each session's repo and
   title. `p` on it opens the epic's own chat, which shows the plan.
2. The chat shows each proposed session with its summary, then the orchestrator's `Order:` and `At
   the end you:` lines (what you will have to merge and publish once the sessions are done). You read it
   there and answer yes: the chat queues `approve <key> rev=<N>`, with the plan's revision it showed
   you. Nothing starts before that. Sessions proposed later need a new approval (see The epic's chat).
3. The orchestrator opens one sub-issue per approved session and queues its start (`/start`). The
   engine starts each as a `go` on that sub-issue, at most `EPIC_MAX_CHILDREN` (config.sh, 3) of one
   epic starting or holding a slot at once. The limit is on starts only: a session woken later by
   feedback is not counted against it.
4. Each session is an ordinary worker with its own tab, its own slot and its own PR (or chain of PRs,
   tracked as one stack). The engine tells the orchestrator when a session starts, reports, opens a
   PR, merges, closes or goes away, and when a start fails. The orchestrator answers with a message
   to a session, the next start, more proposals, or nothing. A session that builds on another's
   work starts when that code is ready in an open PR, not when it is merged or released. In the same
   repository its branch starts from that PR's branch, and its PR moves to the base branch once
   that PR is merged. In another repository it uses a local build of it (a `pnpm pack` package,
   say) from `~/.cache/octopilot/epic-builds/`, opens a draft PR and reports `held` until the
   release.
5. When all of it works together locally, the orchestrator reports `blocked` with your steps in
   order: the PRs to merge, what to release or publish, and the PRs that wait for that release. The
   card shows only the first line, `ready to publish`: say `status` in the epic's chat (`p`) for the
   steps. It merges and publishes nothing, and neither do
   its sessions. It reports again after each merge, with the steps still left. Once
   you tell it you have released, with the versions (`tell <key> -- released <versions>` in the
   epic's chat or the prompter), it tells the sessions that wait to move to them.
6. With nothing left it reports `ready`: the card says `epic finished`, and `x` moves it to Done.
   Closing the issue is yours.

The epic is one card. Its sessions are listed on it and are in no column of their own, and the card
sits in the most urgent column among its own and theirs. A session that needs you puts the card in
Needs you with that session's reason, and its notification is titled `<epic> > <session>`. `⏎` on
the card goes to the orchestrator; in the GUI a double click on a session's line goes to that session.
A session is otherwise reached by its key: `tell <session key> -- <text>` in the prompter, or
`dashboard.sh --action <id> <session key>`.

- Past `WIND_DOWN_AT` no session starts: the queued ones start when it ends, at `WIND_DOWN_UNTIL`
  (config.sh, 06:00 the next morning; empty is midnight).
  `approve <key> rev=<N> (confirmed past wind-down)` lets that epic's sessions start until then.
- While octopilot is paused no session starts.
- `hold` on the epic holds the orchestrator only: no queued session starts and it gets no news
  until `unhold`, and the running sessions carry on.
- Removing the epic removes the orchestrator only. Its sessions stay, as cards of their own.
- A session you remove or detach is `gone`, and its start is refused until the
  orchestrator proposes it again and you approve it.
- A session at its round limit (`capped`) is not on a row of its own: it shows on the card only. The
  orchestrator decides on it first: it queues `grant <key> -- <reason>` (refused for anything but its
  own capped session, and without a reason), and the reason goes to the activity and into the session's
  resume prompt; or it decides otherwise. Meanwhile the card shows the session running, with the note
  `round limit · the orchestrator decides`, and nothing notifies you. It is yours at once when the epic
  is held, its news was dropped, or the orchestrator has no session of its own. It is yours too once
  the orchestrator has reported after both the cap and the news of it, or 20 minutes after the cap
  (`EPIC_CAP_GRACE_SECS`, epic.py), while the session is still capped. Then the card, the stage and the
  epic's chat ask you. `R` on the card resets the rounds of each capped session of that epic in either
  phase, as `R` on a CAPPED row does (the confirm names them, and a session that fails does not stop
  the others). `reset rounds` in the epic's chat does the same for the sessions you name. With none at
  its limit `R` is refused.
- A start that fails (a closed sub-issue, a spawn that failed) shows red on the card with its reason.
  It does not call you: the orchestrator is told, and queues it again once the reason is gone.

Three keys on the card open three different chats; tell them apart:

| Key | Opens | For |
|---|---|---|
| `p` | the epic's own chat (`epic chat`) | reading and approving its plan, and asking how it is going |
| `v` | the orchestrator's session (`orchestrator`) | watching it work. Its sessions' news arrives there: it is not the place to answer |
| `a` | the prompter (`prompter`) | everything else in Octopilot, starting an epic included. Asked about an epic, it gives the stage line and points to `p` |

**The epic's chat.** A claude named `chat-<repo>-<number>`, on `MODEL_PROMPTER`, running
`/octopilot:epic-chat`. In the GUI it is a hidden terminal shown as a popup over the board, as the
prompter is; in the TUI it is a tab `chat <repo>!<number>` of the Octopilot workspace. It is not an
item: it takes no slot, and neither a pause nor the wind-down holds it.

- It starts by itself when its first notice is due, usually when the plan is ready, and opens on
  that plan. `p` starts it when it is missing: with the engine off, after you closed it, after a
  restart. It then resumes its last conversation when that is still there (GUI only). `p` never types
  into it.
- Say `plan` to read the plan, `status` for how it is going: the stage line, what is left for you,
  and each session. After `/clear`, run `/octopilot:epic-chat` again.
- The engine types a notice into it at each moment below, one line starting `[octopilot notice]`,
  once each. A notice is never a question.

  | Moment | Notice |
  |---|---|
  | A plan waits | `Plan ready: N sessions (rev R). Say "plan" to read it.` |
  | More sessions are proposed | `N more sessions proposed (rev R). Say "plan" to read them.` |
  | Sessions need you | `1 session needs you: <ids>. Say "status" for what it asks.` |
  | All of it works together locally | `Ready to publish: everything works together on this machine. Say "status" for your steps.` |
  | A step that had to wait can be done | the report's first line, `your next step: …` |
  | The orchestrator needs you for something else | `The orchestrator needs you: <its report's first line>. Say "status" for the rest.` |
  | Nothing is left | `Epic finished: M/T merged. Closing the issue is yours.` |

  None is typed for `held` reports, PRs opening, sessions starting or merges, while you hold the
  epic, for 10 minutes after a plan was shown and not answered, or when the notice is why the chat
  started (its opening turn says it). A chat that waits on a prompt of its own gets the notice later.
- An approval counts only as a yes to the plan the chat just showed. The engine refuses `approve`
  unless that revision was printed there (`scan.sh epic-plan <key>`) and, under hc, where notices are
  typed, no notice came since: `the plan must be shown again before it is approved: in the epic's chat,
  p on its card`. The herdr TUI types no notice, so there the revision alone counts. A plan that changed
  since is refused too. The chat then shows the plan again and asks again. The request must come from
  that epic's own chat (it carries the chat's epic): the prompter's `approve` is refused.
- It is closed when the epic is removed, detached, cleaned up or acked to Done; `p` on a Done card
  starts it again. A chat left behind is closed with `scan.sh epic-chat <key> --close`.
- With the engine `off` or in `plan` mode no notice is typed and the chat does not start by itself.
- In the herdr TUI no notice is typed, since nothing is typed into a pane you may be writing in:
  the chat only starts, and the desktop notification tells you. It does not resume after a restart.

Once a plan is approved, the card's stage line says where the whole epic is, such as `Building · 6/8
ready · you approve 2 more sessions`. It is counted from the sessions of the approved plan (not the
proposed or the gone ones), so it holds when the orchestrator is silent.

- First, the stage: `Building` until a PR is merged, then `Publishing`, then `All merged`. Instead
  of those, `Ready to publish` when all of it works together locally and nothing is merged yet,
  `Finished` after the orchestrator's `ready` report, and `No sessions left` when every approved
  session went away.
- Then the progress: `6/8 ready` while building (sessions that reported `ready`), `3/8 merged`
  from the first merge on. Under `Ready to publish`, sessions that wait only for the release count
  as ready.
- Last, who is next, highlighted when it is you. The first that applies: `1 session needs you` (it
  is blocked, failed, stalled, capped or its PR was closed, unless an answer you gave it is queued: that
  session counts as at work instead), `you approve 2 more sessions`, `the
  orchestrator needs you` (it stopped on a report that is not a publishing step), `you close the
  issue`, `sessions at work`, `you merge and release`, `you do the steps left`, `the orchestrator
  wraps up`, `the orchestrator is next`.

An epic notifies when you have to act, once each:

| Moment | Notification, after `🔴 <epic>: ` |
|---|---|
| A plan waits | `plan ready: N sessions, p opens its chat`, or `N sessions proposed, p opens its chat` after the first approval |
| A session needs you | titled `<epic> > <session>`, with its reason |
| All of it works together locally | `ready to publish`, once per plan revision, however often the orchestrator reports it again |
| A step that had to wait can be done, or it needs another decision | the first line of its `blocked` report, such as `your next step: merge #217, now on main` |
| Nothing is left | `epic finished` |

A session's PR that becomes ready to merge does not notify, since nothing is merged before the end, and
neither does a `held` report.

The orchestrator may queue only `/child --name <id> --title "<title>" <owner/repo> <summary>`,
`/start <id> <owner/repo!N>`, `tell <session key> -- <text>` to its own sessions (the session reads it
as the orchestrator's, not yours) and `remove <its own key>`. It may not `go`, `approve`, hold,
`/investigate` or `/handoff`. A session may queue what any worker may (below), and none of the
orchestrator's forms. `/start` is refused until you approved that session. The engine enforces this
for every request an agent sends as itself (`--from`, or `OCTOPILOT_KEY` in its environment). A request
queued with neither counts as yours, and only the orchestrator's prompt keeps it from doing that, or from
opening issues with `gh` before the approval.

A worker agent queues its own requests with `scan.sh request --from <key> "<form>"` (the
`--from` defaults to `$OCTOPILOT_KEY`): `remove <its own key>`, `/handoff <owner/repo>
<task>`, or `/investigate <owner/repo> <question>`. Both take `--name <slug>` and `--title
"<title>"` before the repo: they name the new session's key, branch and card title (no
flags: picked from the words). `/investigate` also takes `--read-only`. Anything else is
refused at once, and the drain checks the request again. The queued request is logged as a
`request` event with the worker's key. A `/handoff` starts a new investigation of the task
(`handed_from` names the worker, and its prompt says so), then removes the worker's tab
and worktree. It is not started while that worktree has unsaved work, and the worker is
removed only once the new session is up. It waits while paused, and passes the wind-down
and the cap, since it frees the slot it takes. A worker's `/investigate` waits for a slot
and a pause like the user's, but passes the wind-down: a worker queues one only when you asked it to. Each refusal or hold of a worker's request is written on its card in
Needs you.

## Keys

| Key | Does |
|---|---|
| `↑↓` / `jk` | move |
| `⏎` | go to the agent: in the GUI, its space, then its tab (a settled one comes back), then the agent's terminal; in the TUI, the agent's pane |
| `v` | the agent (on an epic card, its `orchestrator`) in a popup over the dashboard; `ctrl+b q` closes it and leaves the agent running |
| `a` | go to the prompter (refused when none runs) |
| `t` | shell in the item's worktree: in the GUI, a new tab in its space (the Octopilot space for a worker tab) |
| `o` | the card's link in the browser, first that exists: its GitHub stack page, else its own PR or issue, else its epic, else a related PR or issue. Opened on the computer you are at (the mod runs `xdg-open`, `open` or `start`), not on the octopilot's machine; the TUI opens it with `$BROWSER`, else `open` on a Mac, else `xdg-open`; no URL: `dashboard.sh --action browser` |
| `p` | on a card with a review draft: open the draft in the reader, with each PR's verdict, body and inline comments (`dashboard.sh --action draft <key>` prints the same text). In the reader, `y` publishes it as your review (`y update the draft` when the PR moved; no `y` while it is publishing), ignored for the first half second and while held; `o` opens the PR, `j`/`k`, `↑↓`, space and `PgUp`/`PgDn` scroll (the GUI scrolls with the wheel), `q` or `Esc` goes back. No other key does anything there. On an epic card (`epic chat`): opens that epic's own chat, starting it when it is not running: a popup in the GUI and the `--terminals` layout, its tab in the herdr TUI. It types nothing. The chat shows the plan when one waits, else where the epic stands (see Epics) |
| `g` / `n` | on a Pick next row: queue `go <key>` / `no <key>` for the engine (press twice; past `WIND_DOWN_AT` the second press confirms starting anyway, and the alert's `g` sends it with `(confirmed past wind-down)`). With every slot taken the `go` is queued and starts when one frees: the prompt says so (`6/6 active: it starts when a slot frees`), and there is nothing more to confirm |
| `R` | on a CAPPED row: reset its review rounds to 0/`MAX_REVIEW_ROUNDS` (press twice). An agent-driven item is resumed by a queued prompt, as the prompter's `grant` resumes it (`scan.grant_rounds`), so its agent carries on; any other item is reviewed again by octopilot. On an epic card with a capped session: reset the rounds of each capped session of that epic the same way (see Epics); refused when none is capped |
| `e` / `x` | `e` on a PR pushed to since your review: queue a re-review without waiting for the re-request (press twice). On a read-only investigation's or an epic's `ready` report, `x` marks it read and it goes to Done |
| `b` | on one of your own PRs (a tracked fix item with a PR): queue `rebase <key>`, which sends its agent the rebase prompt now, whatever its reviews or checks (press twice; the prompter's `rebase`). It is queued while `REBASE_MAX_CONCURRENT` rebases are running or every slot is taken (see Slots). Refused on a card you hold, on MERGED, RESTACK, CLOSED, GONE and DONE rows, while its rebase is running, and while one is queued (`rebase queued`); the engine also refuses it when the agent is not live or a rebase is already queued for it |
| `i` | start an investigation: type the repo, the question, and whether it is read-only. Past `WIND_DOWN_AT` the second press confirms starting anyway, as for `g`. With every slot taken it is queued and starts when one frees |
| `P` | pause / resume octopilot (press twice). A pause starts and wakes no agent: `go`, `investigate`, `handoff` and `re-review` wait in the inbox until resume, and so do the row actions, the queued prompts and a `tell` to an idle agent (see Slots). The rest runs: prompts for agents already at work, cleanups, the other requests, the dashboard and its GitHub refresh |
| `z` | detach a tracked item: closes its tab (or its workspace or space), keeps the worktree, stops tracking it (press twice) |
| `del` / `⌫` | remove a tracked item: deletes its tab (or its workspace or space) and worktree, stops tracking it (press twice). Forced: uncommitted files and unpushed commits are lost, and the confirm says so, as it does for a review draft (`its review draft is discarded`). The confirm says what goes: `tab and worktree deleted`, `workspace and worktree deleted`, or `worktree kept` for an item with no session. Refused on MERGED and RESTACK rows: the engine handles those |
| `r` | refresh from GitHub now |
| `d` | on a tracked card: hold it / resume it (press twice; the prompter's `hold` / `unhold`). It goes to On hold, keeps its tab or workspace and gives its slot back once its agent stops; the engine still merges and cleans up |
| `D` | show / hide the Done rows (DONE, GONE; hidden by default) |
| `q` | quit |
