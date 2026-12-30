# Octopilot GUI contract (herdr-app)

The herdr-app interface is native mods over the same backend the TUI uses. All
decisions stay in Python (dashboard.py / scan.py); mods only render and send
actions. `$DIR` is the octopilot code dir (`props().dir`, else
`shared("octopilot.dir")`, else `~/src/octopilot`); `$STATE_DIR` is
`props().state_dir`, else `shared("octopilot.state_dir")`, else
`~/.local/state/octopilot`.

## Pieces

| piece | where | role |
|---|---|---|
| headless dashboard | `dashboard.sh --headless` in an hc terminal (hidden engine terminal, in no tab, see herdr/README.md) | runs every dashboard loop (the GitHub refresh with `scan.py tick`, the engine's `drain`, notifications, desktop notify, sidebar tokens) and writes `$STATE_DIR/view.json` |
| `octopilot-dashboard` mod | pane in the Octopilot tab | renders view.json, keyboard + mouse, sends actions |
| `octopilot-chat` mod | pane in the Octopilot tab | the prompter as a chat over its hc terminal |
| `octopilot-kitchen` mod | pane above the `octopilot-chat` mod, in the Octopilot tab, 300 px tall (split down from the chat, then swapped above it by open-gui.sh) | the takoyaki kitchen chef: reads view.json `pan` and `kitchen`, and `scan.sh speech` for the engine's last lines. Props: `dir`, `state_dir`, `pane_name`. Its pane is named (role and checkout hash) by open-gui.sh with `pane.rename`, and the mod finds its pane by `pane_name` (its machine, see Remote spaces) |
| `herdr/open-gui.sh` | launcher | builds the space, starts terminals through hc with `--session-id` (through the user's shell, so the gateway env reaches claude), hides the engine terminals in no tab (the default; `--show-engine` shows them in a third tab, a window step), reads the layout from herdr-core, gives the code agent its own tab (its claude, never parked), opens the mods: the OCTOPILOT tab is the kitchen over the chat on the left, the dashboard on the right |
| `scan.sh layout-plan`, `layout-done` | `scan.py`, no window needed | `layout-plan` prints `$STATE_DIR/layout.json` (written by open-gui.sh) with the live facts: `live_space` and `pending`, the `terminals` of headless, prompter and code, `code_tab`, `engine_tab`, `worker_tabs` with their `label`s (the tab's item title, else the agent), `settle_worker_tabs`, `layout_pending`; it fails when there is no layout. `layout-done` removes `$STATE_DIR/layout-pending` once the window steps are done |
| `octopilot-launcher` mod | palette entry "Open Octopilot" (no view) | runs `herdr/open-gui.sh --close-launcher` in a new tab |
| `herdr-app/install.sh` | installer | symlinks mods into `~/.config/herdr-app/mods/`, removes links of ours that point into this checkout's mods but whose mod (folder without `mod.json`) is gone, and deletes that folder when it holds only herdr's generated files (`gpui-kit.d.ts`, `jsconfig.json`; never a foreign link, a real folder, or a folder with any other file), adds the `octopilot` program (the group picker) and one `octopilot-<name>` program per known group to `programs.json` (rerun it after creating a group), removes a `layouts/octopilot.json` of ours (older versions wrote one; no layout is written now); `--key` also binds ctrl-alt-o |

## Remote spaces

The Octopilot space can sit on another machine (herdr-app shows it from this
computer's core). Each mod finds its space's machine: its pane's tab, then the
space, `spaces()[i].machine` (null: here). Its `exec` and `readTextFile` calls
take `{ on: machine }`, so `$DIR`, `$STATE_DIR`, `scan.sh`, `dashboard.sh` and
`view.json` are that machine's. A remote space uses its props only: the
dashboard and the kitchen need `dir` and `state_dir`, the chat needs `dir` (a
missing one shows "no octopilot dir for <machine>"). home() and shared paths are
this computer's.
Until the machine is known (no pane or tab found, or a name not matched), a mod
reads nothing and refuses its sends with a notice. `watchFolder` is local only:
a remote copy polls `view.json` every 2 s. A bare terminal from `scan.sh` (`t7`)
is `<machine>/t7` for herdr. The dashboard's focus, peek,
shell and prompter rows run in this viewer's herdr-app with the machine's ids
(`<machine>/<space>` for the space, `<machine>/<session>` for a tab session,
`<machine>/<pane>` for the terminal: `space.select`, `tab.select`, `agent.focus`,
`terminal.peek`, `tab.new`; see `remoteSteps` in the dashboard's `model.js`), not through
`dashboard.sh --action`, which would drive that machine's window. The `plan` row sends `--action plan <key> --arg
open=0` to the machine, which starts the epic's chat there when it is missing and shows nothing. The mod then looks in
`terminals()` for that machine's terminal labelled `octopilot.agent=<epic.chat.agent>`, every 500 ms for up to 10 s,
and peeks it in this viewer (`terminal.peek`); when it finds none it says `the chat of <label> is starting: press p
again`. Rows whose
backend is the herdr TUI say so; an epic card of that kind starts no chat (`chatBackendRefusal`), since there is no
terminal to peek. The `o` key opens a row's https link on this
computer.
The launcher (`open-gui.sh`) reads the layout from herdr-core (`scan.sh core-layout`) and never
starts a herdr-app window. With no window on the machine it runs on, it still builds the Octopilot
space in herdr-core (labels only), and leaves the window steps in `layout-pending` for a run with a
window (see herdr/README.md). To recover a remote space, run Open Octopilot from a space on that
machine, so the run is that machine's. Keep one herdr-app window per machine's layout: with two, the
newest document wins.

## view.json (written atomically by `dashboard.sh --headless`, on change and at least every 5 s)

Mods treat a view whose `generated_at` is older than 15 s as stale (no headless dashboard running).

```jsonc
{
  "v": 1, "generated_at": 1732530000.0,           // epoch seconds
  "header": {
    "needs": 2, "running": 3, "hold": 1, "pick": 14, // running counts the Running column only; hold counts every On hold entry
    "active": 4, "max_active": 6, "untracked": 1,   // active = the tracked cards in play (not on hold, not done); not the slot count
    "slots": 3, "slots_epics": 1, "queued": 2,      // slots = agents holding one of the max_active slots now, untracked ones
                                                    // included; slots_epics = those of them that are epics' sessions (not the
                                                    // orchestrators); queued = the work waiting for a slot (see Queue)
    "github": {"state": "ok|stale|old|refreshing|none", "age_s": 42, "error": null,
               "refused": {"why": "rate-limit|error", "since": 1732529000, "until": 1732532600, "cards": 2, "lists": true,
                           "label": "GitHub refuses reads (rate limit) until 14:30 · 2 cards and the pick list show their last state"}},
                                                    // refused: null unless GitHub refused a read in the last scan; then the
                                                    // header shows label in place of the age, and until is the epoch the
                                                    // refusal lifts (null when unknown), cards the tracked cards on their last
                                                    // state, lists whether the pick list is too
    "last_tick_s": 120,                             // seconds ago, null = never
    "engine": {"mode": "on|plan|off", "state": "off|idle|scanning|acting|stale",
               "since_s": 42, "last": Last},        // the engine (scan.py tick and drain). state: off = mode off;
                                                    // idle; scanning = a GitHub pass; acting = running actions
                                                    // (pan.busy); stale = one tick or drain running past 900 s.
                                                    // since_s: seconds that state has held, null when idle or off.
                                                    // last: the engine's last printed lines, null before its first run
    "paused": false,
    "wind_down": {"state": "yes|no|off", "at": "16:00"}
  },
  "columns": [                                      // always these four, in this order; mods find them by id and skip unknown ids
    {"id": "running", "title": "🟡 Running", "hint": "agents at work, their own CI waits and review loops included; ⏭ = the engine acts on it next", "entries": [Entry]},
    {"id": "needs",   "title": "🔴 Needs you", "hint": "waiting on you", "entries": [Entry]},
    {"id": "hold",    "title": "💤 On hold", "hint": "waiting on someone else, or held by you; gives its slot back once its agent stops", "entries": [Entry]},
    {"id": "done",    "title": "✔ Done",      "hint": "finished; gives its slot back once its agent stops", "entries": [Entry], "hidden": 3}  // entries lists every Done entry; hidden = their count, for the D label; the mod draws no Done column until D toggles
  ],
  "pick": [ {"repo": "owner/repo", "entries": [Entry]} ],   // scan order, never re-sorted; Entry.index = the # shown
  "notes": [ {"kind": "UNCLONED|STALE", "key": "owner/repo#12"} ],  // a tracked card whose GitHub read failed stays in its column, marked stale (Entry.stale)
  "activity": [ {"at": 1732530000.0, "kind": "report", "key": "repo#12", "detail": "ready: tests pass"} ],  // last 6, no ticks, newest first
  "kitchen": [Log],                                 // last 20 events that have a line (heartbeats have none), oldest first
  "pan": Pan,
  "global_actions": [Action]                        // refresh, pause|resume, investigate, toggle_done, prompter
}
```

Placement (first match wins; a card is in one column):
1. MERGED, RESTACK: Running, with the `engine` badge.
2. GONE: Done. CLOSED: Needs you.
3. `engine_error`, or a queued send that failed: Needs you.
4. Agent waiting for the user: Needs you (asking). This covers REVIEW, BOOTING, FEEDBACK and REBASE too.
5. REVIEW, BOOTING, FEEDBACK, REBASE: Running, with the `engine` badge.
6. Agent running: Running.
7. Held by you, with no newer needs report: On hold.
8. Live report blocked, failed, stalled or capped: Needs you. Held: On hold. Read-only `ready`, and an epic's:
   Needs you until acked, then Done.
9. CAPPED, STALLED (a quiet agent, or one that asked the user something: see `kind`), READY, PUBLISH, BLOCKED: Needs you. HOLD, PUSHED (the author pushed after our review and has not re-requested it): On hold. DONE: Done.
10. Stalled on the dashboard's live check: Needs you. Otherwise Running.

A queued send without error gets the `engine` badge wherever the card sits. A read-only `ready` report in Needs you
is not in play (header.active does not count it).

A need the user has answered is not waiting for the user: when rule 8, 9 or 10 would put a card in Needs you, and a
`publish`, `tell`, `grant` or `go` the user asked for on it, or a `re-review` the user asked for that the engine would
accept (a comment PR under the review cap), is waiting for a slot (the `queue` below), the card is in Running with that
`queue` badge. A `re-review` that would be refused, and a `go` request still in the inbox (it starts an item that is not tracked yet), answer nothing.
It does not notify. CLOSED, `engine_error`, a failed send and asking (rule 4) stay in Needs you, as does a card whose only
queued prompt is the engine's own (feedback, rebase, epic news, review). `section` is the column the card is in: `running`, `needs`,
`hold`, `done`, or `pick` for a pick row.

An epic's sessions are folded into its card (see Epic): a tracked session is in no column, and the epic's card is in
the most urgent column among its own placement and its sessions': Needs you, then Running, then On hold, then Done.
`header.needs`, `running` and `hold` count cards, so a folded session is not in them; `header.active`, `slots`,
`slots_epics` and `queued` count sessions, the folded ones included.

Last (the engine's last output, `header.engine.last`): `{"at": 1732530000.0, "verb": "tick|drain", "lines": ["…"]}`,
the last 12 non-empty lines the engine command printed, `verb` being the command that printed them.

Log (one kitchen line, takoyaki's feed.ts `react()`):
```jsonc
{"at": 1732530000.0, "kind": "report", "mood": "happy", "text": "ready repo#12: …", "good": true,
 "key": "owner/repo#12" /* null when the kind has no item */, "ms": 4000 /* how long the mood lasts */,
 "tone": "good|bad|info" /* feed.ts's tone: good = green line, bad = red, info = plain */,
 "burst": "sparkle" /* steam|batter|sparkle|smoke|bang|heart|zzz|ink|null */}
```

Pan (takoyaki's pan and chef, from register.tsx `frame()`/`resting()`). The dashboard's pan is the reference: the board's sections decide it (balls: neither On hold nor Done). The plugin's band (feed.ts `readKitchen()`) approximates it from the snapshot rows, so it may differ for a held card with a running agent or an engine_error card; the two are not promised to match:
```jsonc
{
  "holes": 6,                                       // header max_active
  "paused": false, "busy": false,                   // busy = the engine is acting (header.engine.state == "acting")
  "balls": [{"key": "owner/repo#12", "label": "repo#12",
             "state": "raw|cooking|burnt",          // burnt = its card is in Needs you, never the agent's last report
             "heat": 0.4,                           // cooking age / 25 min, capped at 1 (feed.ts browns them)
             "focus": true}],                       // the newest event's item, if it is on the pan (at most one).
                                                    // No ball focused: the mod uses hole 0. While pan.busy the
                                                    // focus walks along the pan, hole floor(t / 1.2 s) % balls
                                                    // (register.tsx), so the mod animates it itself
                                                    // one per tracked item in neither On hold nor Done, oldest first by added, at most holes
                                                    // (with more, the burnt ones keep theirs)
  "shelf": [{"key": "owner/repo#7", "label": "repo#7"}],   // the Done column's tracked items, oldest 8 by added, oldest first (scene.ts boxed.slice(0, 8))
  "shelf_total": 3,                                 // all the Done column's tracked items, for "N on the shelf" (register.tsx)
  "hold": [{"key": "owner/repo#9", "label": "repo#9"}],   // the On hold column's tracked items, oldest 8 by added, oldest first
  "hold_total": 1,                                  // all the On hold column's tracked items (header.hold counts every On hold entry)
  "chef": {"mood": "happy", "since": 1732530000.0,  // the transient mood, else the rest mood
           "ms": 4000,                              // the transient mood's duration; 0 when resting
           "resting": "busy|doze|idle"}            // busy, idle for 10 min (doze), else idle; older backends send "sleep" while paused
}
```

Entry:
```jsonc
{
  "key": "owner/repo#12", "label": "repo#12" /* "repo#12 +2" for stacks */, "index": 3 /* pick rows only */,
  "kind": "WORKING", "section": "running", "title": "…", "draft": false, "url": "https://…" /* the browser action's link: the stack page, else the row's PR or issue, else the epic, else a related one; null when none */,
  "checks": "pass|fail|pending|none", "agent": "running|waiting|idle|stopped|error|null",
  "rounds": 1, "max_rounds": 3, "quiet_s": 600, "stalled": false, "needs": false, "why": "ready to merge",
  "driver": "agent|orchestrator|null",              // who drives the item; rounds is 0 (not null) for agent
  "note": "…" /* a PUBLISH row: review.note when it has one */, "pick_kind": "issue|review requested|review only|adopt PR|your PR",
  "session": "tb…|w…:t…|sp…|w…|null", "space": "sp…|null", "backend": "hc|herdr|null", "pane": "t7|null", "path": "/…|null",
  "branch": "…", "pr": 12, "stack": 1, "open": true, "tracked": true,
  "hold": {"by": "you", "reason": "waiting on the schema"} /* the item's hold whatever its section, or null; by: you (held by the user), reviewer, author, wind-down (a follow-up review that starts when it ends) or agent (the agent's own `held` report: only the agent resumes it, by a message); reason is a string, "" when none was given (for reviewer and author, the row's note) */,
  "parked": true,                                   // alias: true when hold.by is "you"
  "engine": {"action": "cleanup", "label": "cleaning up"} /* the ⏭ badge, see Engine badge; null when nothing is pending */,
  "queue": {"ahead": 2, "label": "waits for a slot, 2 ahead"} /* the ⏳ badge, see Queue; null when nothing of the card waits for a slot */,
  "cause": "report:failed:1732530000" /* opaque to mods: the reason string notifications key on, or null */,
  "report": "blocked|failed|stalled|held|null" /* the live report state behind a BLOCKED row (blocked, failed, stalled) or a HOLD row (held), else null; a capped report shows as CAPPED with null */,
  "rebase": {"state": "needed|running", "why": "conflict|behind|null", "label": "needs rebase|rebasing|rebase queued"} /* the rebase of a tracked fix PR, see Rebase; null when it needs none */,
  "cap": {"label": "Round limit reached (3/3)", "reason": "re-requested at 14:00", "action": "grant"} /* a CAPPED row's round limit: label replaces why, reason is the note (why it stopped: a re-request, new commits after the last round, the agent stopped, or the stack grew after the last round), action is the id of the action that clears it, or null when the row has none; null for any other row */,
  "closed": {"pr": 228, "layer": false, "label": "closed", "reason": "closed without merging", "action": "remove"} /* a CLOSED row's closed PR: the row's layer=#N when a stack layer closed (then pr is that layer and layer is true), else the card's own PR; label is the pill's text without the ✕, reason the status text, action the remove action's id when the row allows it, else null; null for any other row. The mod strikes the card's label unless layer is true */,
  "review": {"state": "ready|stale|publishing", "verdict": "approve|changes|mixed", "label": "review ready", "comments": 3, "layers": [{"pr": 2032, "event": "APPROVE|REQUEST_CHANGES", "comments": 3, "head": "9893d13", "stale": false}], "at": 1797590000, "note": "…", "action": "draft"} /* a drafted review, see Review; null without one */,
  "requested": true                                 /* a pick row whose review GitHub lists as requested from you (teams included); false otherwise */,
  "auto": {"state": "on|held|started", "label": "auto"} /* the auto-start of a requested review, see Review; null otherwise */,
  "epic": Epic                                      /* an epic's sessions, see Epic; null on every other entry */,
  "stale": true, "stale_s": 720                     /* a tracked card whose GitHub read failed: it keeps its last row, and stale_s is how
                                                       long ago that read was (null when it was never read). The engine takes no action on it. The mod marks it old; false otherwise */,
  "actions": [Action]                               // exactly the TUI's allowed actions for this row
}
```
`kind` is any of the scan's row kinds (WORKING, READY, CAPPED, …). The new ones are `BLOCKED` (the agent reported blocked,
failed or stalled; `report` gives which) and `HOLD` (held by you, held by its agent, or waiting on a reviewer or author).
`DONE` is finished only; a review you approved is DONE and comes back as a re-review when its author pushes past the
approval and re-requests your review (a push alone, or a re-request alone, does not). `REBASE` is a fix PR that is
otherwise ready to merge and conflicts with or is behind its base: the engine sends its agent the rebase prompt (see
Rebase).
`STALLED` on an agent-driven item is an agent that is not running and has sent nothing for `AGENT_STALL_MIN` minutes:
its `why` is "agent not reporting" and its `note` is `last said: …`, the last line of the agent's last message in its
transcript (at most 160 characters), or `agent not reporting` when there is none. A card stalled on the dashboard's
live check (placement 10) has the same `note`. It is also, at once, an idle agent whose last message ends its
transcript with a question and is newer than the last prompt sent to it (never an epic): the `note`
is `asked you: …`, the `why` "agent asked you something" and the `cause` `asked:<the message's time>`, so each
question notifies once.
`CLOSED` is a PR closed without merging: the mod shows the `closed` pill and its `remove` button (see `closed`).
`PUBLISH` is a comment-mode item whose agent drafted its review and is idle: nothing is posted until the user
publishes it (see Review).

Engine badge (`engine`), the engine's next action on the card:

| action | label |
|---|---|
| `cleanup` | cleaning up |
| `restack` | restacking |
| `review` | starting review |
| `boot` | sending review |
| `feedback` | sending feedback |
| `rebase` | rebasing |
| `send` | the queued send's reason, e.g. `rebase`, `restack` or `resume` |

The mod renders "⏭ <label>". A pause and the cap (`max_active` slots in use) hold the actions that wake an agent (review, boot,
feedback, rebase and a queued send, unless the item's agent is already at work); the card then has `queue` set, and the
mod and the TUI show the ⏳ badge in place of this one. Cleanup and a restack's bookkeeping are never held. `engine` stays set when a REVIEW, BOOTING,
FEEDBACK or REBASE card moves to Needs you, so the card can still show what is pending. An `engine_error` card keeps `engine`
set to the failing action, and its note carries the error. When a card has both a row action and a queued send, the
row action wins for `engine`. It is null when nothing is pending.

Queue (`queue`), the card's wait for one of the `max_active` slots:

| label | when |
|---|---|
| queued (paused) | octopilot is paused, whatever the card's place |
| waits for a slot, next | `ahead` is 0 |
| waits for a slot, N ahead | `ahead` is N |

`ahead` is the card's index in the queue, which is in the order slots are given: the `go`, `/investigate` and
`re-review` requests in the inbox, as they came; then the queued sends whose item holds no slot and that have not
failed (a blocked one is still queued), oldest first; then the row actions that found no slot, the one waiting
longest first (only while the engine is on: plan and off leave no row waiting; a cleanup or a restack cut by the
tick's time budget waits for nothing and is not listed). A card with several entries takes its first. An
investigation has no card until it starts, so it is counted in `ahead` and in `header.queued` and shown on no card;
a pick row whose `go` waits carries `queue`. A request counts from the moment it is queued, before the engine has
looked at it. The mod renders "⏳ <label>" (`queueBadge`), truncated on a narrow card, and the header
`<slots>/<max_active> active (<slots_epics> in epics) (+<untracked> untracked) · <queued> queued` (`slotsLabel`; the
last three parts only when positive, and a view without `slots_epics` has no epic part; a view without `slots` counts
`active`). The TUI header uses the same order. `header.slots` counts
an item whose agent is running or asking (not one in error) or whose last prompt is unanswered, and each untracked
session whose agent is running or asking; `header.slots_epics` counts those of them that are sessions of an epic (the
orchestrator is a card of its own, so it is not counted). `herdr/README.md` (Slots) has the rules.

Rebase (`rebase`), set on a tracked fix PR only (never on a comment-mode PR):

| state | why | label | when |
|---|---|---|---|
| `running` | null | rebase queued | a manual rebase or a restack prompt is queued and waits for a slot (the item's pending send), or the row is REBASE and `queue` is set |
| `running` | null | rebasing | the row is REBASE (sent this tick), or a rebase prompt went out and the agent has not reported since. A STALLED row is not running, and neither is a silent rebase (below) |
| `needed` | `conflict` or `behind` | needs rebase | GitHub says the PR conflicts with its base (`conflict`) or is behind a base that requires up-to-date branches (`behind`), and no rebase is running |

It is null otherwise, also while GitHub has not computed the merge state yet. A stack takes its need from its bottom
PR. The mod renders `label` as a pill on the card, in any column, except that a card whose engine badge is a rebase
(the REBASE row) shows only the badge; the TUI renders "↻ <label>", and leaves it out on a REBASE row, whose engine
badge already says rebasing. A rebase stops counting as running (its card turns `needed` again) when a later report
comes, the row is STALLED, or it is silent: its agent is not running and nothing has come from it (its marker's `at`
or the agent's `last_seen`, the later) for `AGENT_STALL_MIN` minutes. A silent rebase on an unchanged head keeps its
row READY, so only the age frees its slot. A READY card with a need and passing checks (or none) is in Needs you with
`why` "rebase"; with red CI it keeps `why` READY ("CI is red"). The engine does not rebase a READY card by itself,
because `REBASE_AUTO` is off, its checks are running, its agent is running, or a rebase prompt already went out for
this head. A rebase needs a rebase slot (`REBASE_MAX_CONCURRENT`) and one of the `max_active` slots. A manual rebase or
a restack waiting for either shows `rebase queued` while it is a pending send, and so does a REBASE row waiting for
either.

Review (`review`), set while a comment-mode item has a review draft: on its PUBLISH row, and on its WORKING row
while the draft is being published or updated (null while the first draft is written, or the agent works on
something else):

| state | label | when |
|---|---|---|
| `ready` | review ready | a PUBLISH row, no drafted PR moved |
| `stale` | PR moved since the draft | a PUBLISH row, and a drafted PR has commits the draft does not cover |
| `publishing` | publishing | a `publish` send is queued, or one went out in the last 10 minutes and the agent is running |
| `publishing` | updating the draft | the same, or a WORKING row, with a drafted PR that moved |
| `publishing` | posted, waiting for GitHub | a publish went out in the last 10 minutes, the agent is not running, and the draft is not cleared yet |

A publish older than 10 minutes with an idle agent is `ready` (or `stale`) again. `verdict` is `mixed` when a stack's
layers differ. `comments` counts the inline comments of every layer. `layers` are the drafted PRs, bottom to top, one
for a plain PR; `head` is the drafted commit's first 7 characters, and `stale` marks a PR that moved. `at` is when the
draft was registered, `note` the agent's paragraph ("" without one). `action` is `draft` when the row allows it, else
null. The mod (`reviewView`) renders the verdict as a pill (`✓ approve`, `± changes`, `± mixed`), `label` in place of
the kind, the comment count on a `ready` card, a line per layer on a stack (the first 3, then `+N more layers`; `·
moved` on a stale one), and a button that sends `action`: `read & publish` (ready), `read & update` (stale), none
while publishing. No rounds are shown. The notification's cause is `PUBLISH:<drafted time>`: once per draft, again when
the agent registers a new one.

Epic (`epic`), set on the card of an epic's orchestrator (an issue item started with the request `epic <key>`):

```jsonc
{
  "approved": true,                                 // the user approved a plan at least once
  "limit": 3,                                       // EPIC_MAX_CHILDREN: its sessions starting or holding a slot at once
  "counts": {"total": 5, "proposed": 0, "approved": 0, "queued": 1, "starting": 0, "failed": 0,
             "running": 2, "needs": 1, "hold": 0, "done": 0, "merged": 1, "gone": 0},   // the sessions by `state`
  "headline": "saas-backend#996 blocked: needs a decision on …",   // the first session in Needs you: its label, why and note; else null
  "stage": {"id": "building", "head": "Building", "progress": "6/8 ready", "next": "sessions at work",
            "who": "you|sessions|orchestrator", "text": "Building · 6/8 ready · sessions at work"},   // see Stage
  "chat": {"agent": "chat-saas-backend-990"},      // the agent name of the epic's own chat, running or not; see Chat
  "children": [{                                    // one per session, in the order they were proposed
    "id": "labels-api", "title": "Labels API", "repo": "vocdoni/saas-backend", "summary": "…",
    "state": "proposed|approved|queued|starting|failed|merged|gone|running|needs|hold|done",
    "tracked": true,                                // it has an item, whose entry gives kind, agent, checks, stack, note, why, url,
                                                    // session, pane and open (null, 0 or false without one)
    "key": "vocdoni/saas-backend#996", "label": "saas-backend#996 +1",   // null until /start names its sub-issue
    "kind": "WORKING", "agent": "running", "checks": "pass", "pr": 996, "stack": 2,
    "note": "…", "why": "blocked", "url": "https://…",
    "error": null,                                  // why its start failed (state failed)
    "queue": {"ahead": 1, "label": "waits for a slot, 1 ahead"},   // its start or prompt waiting for a slot, see Queue; else null
    "session": "tb…", "pane": "t7", "open": true
  }]
}
```

A session's `state` is its own until it has an item: `proposed` (by the orchestrator), `approved` (by the user's
`approve <key> rev=<N>`), `queued` (the engine has not released its start yet), `starting` (its `go` is in the inbox) or
`failed`. A tracked session has the column its card would be in (`running`, `needs`, `hold`, `done`). After that it is
`merged` (its PR merged and was cleaned up) or `gone` (its session went away some other way; one the user removed needs a
new proposal and approval before it starts). A session's `note` does not repeat its `why`.

Stage (`stage`) is where the whole epic is, computed for each view by `epic.stage`. `progress` and `next` may be null,
`text` is the parts that are not, joined by ` · `, and `who` is whose move it is. It counts the sessions of the approved
plan, those not `proposed` and not `gone`:

- T of them, M merged, R ready (merged, or reported `ready`), and P proposed besides.
- Stuck: it reported `blocked`, `failed`, `stalled` or `capped`, or its PR was closed.
- Active: queued, starting, or started and working. An `approved` session waits for the orchestrator's `/start` and
  is not active, and one that reported `held` is in no group.
- Publish: the orchestrator's last report is `blocked` and its first line starts with `ready to publish` or `your
  next step:`.
- The orchestrator is stuck: it is not running, its last report is `blocked`, `failed`, `stalled` or `capped`, and
  that is not a publish.

With no session in the plan (T = 0), the first row that matches:

| id | when | head | progress | next | who |
|---|---|---|---|---|---|
| `planning` | P > 0, orchestrator running | `Writing the plan` | `{P} proposed so far` | | orchestrator |
| `plan` | P > 0 | `Plan ready` | `1 session`, `{P} sessions` | `you approve it` | you |
| `none` | a plan was approved | `No sessions left` | | `the orchestrator is next` | orchestrator |
| `assessing` | otherwise | `Assessing the issue` | | | orchestrator |

Otherwise the head is `All merged` when M = T, else `Publishing` when M > 0, else `Building`, and the id is `merged`,
`publishing` or `building` after it. The progress is `{M}/{T} merged` when M > 0, else `{R}/{T} ready`. Two rows
replace them, as given. The first row that matches:

| when | next | who |
|---|---|---|
| a session is stuck (a started session whose status is blocked, failed, stalled or capped, and whose user answer is not queued) | `1 session needs you`, `{n} sessions need you` | you |
| P > 0, orchestrator not running | `you approve 1 more session`, `you approve {P} more sessions` | you |
| the orchestrator is stuck | `the orchestrator needs you` | you |
| its last report is `ready` | id `finished`: `Finished · {M}/{T} merged · you close the issue` | you |
| a session is active | `sessions at work` | sessions |
| publish, M = 0 | id `publish`: `Ready to publish · {R + held}/{T} ready · you merge and release` (the held sessions wait for nothing but the release) | you |
| publish, M > 0 | `you do the steps left` | you |
| M = T | `the orchestrator wraps up` | orchestrator |
| otherwise | `the orchestrator is next` | orchestrator |

The card draws the line for every id but `assessing`, `planning` and `plan`, which the plan banner already says. The
engine keeps the same object, with the time `at` its id last changed, in `item["epic"]["stage"]` of `state.json`, where
the prompter and the epic's chat read it. That copy is one tick behind.

Chat (`chat`): each epic has a chat of its own, a claude running `/octopilot:epic-chat` under the agent name
`chat.agent` (`chat-<repo>-<number>`, at most 32 characters). Under hc it is a hidden terminal, in no tab and no
space, labelled `octopilot.agent=<name>` and `octopilot.epic=<key>`; under the herdr TUI it is a tab `chat
<repo>!<number>`. It is not an item and takes no slot. The engine starts it when its first notice is due, and the
`plan` action starts it when it is missing. The plan is read and approved there, never in the prompter: an `approve`
is refused unless its request came from that epic's chat (the inbox entry's `chat`, the chat's `OCTOPILOT_EPIC`) and
its plan revision was printed there by `epic-plan`. Under hc, where the engine types its notices into the chat, the
revision must also be the last one shown since the last notice; the herdr TUI types none, so there the revision
alone counts. The notices are lines starting `[octopilot notice] `, typed under hc only, and each is logged as an
`epic-notice` event with the epic's key and the `text`.

The card's own fields are the orchestrator's: `section` is the rolled-up column and `needs` follows it, while `kind`,
`why`, `note`, `report` and `cause` stay its own. A plan waits for approval when `counts.proposed` is above 0 and
`agent` is not `running`; a `why` it has is then `plan ready: N sessions, p opens its chat` (`N sessions
proposed, p opens its chat` once `approved`). `actions` always has `plan` (p, "epic chat"). On an
epic card `peek` (v) is labelled `orchestrator`. No action approves: `approve` is the request of the epic's chat. `ack`
is in `actions` on an epic's unread `ready` report, and moves it to Done.

The mod (`epicView`) renders the orchestrator's status (`waiting for your approval`, `epic finished`, `waiting on
sessions`, else the kind), a pill (`◇ plan ready`, `● N needs you`, `✓ all done`, else `epic`), the plan banner (`head`,
`body` and `how`: with a `plan` action, `p opens this epic's own chat, which shows the plan. Answer yes there, not in
the orchestrator's session (v) or the prompter (a).`; without one, a view from an older backend, `Say in the prompter, your chat with Octopilot:
approve <number>. The orchestrator's own session (v) is not the place to answer.`), with a `read the plan` button (`p`) when
the plan has the action (else the `prompter` button, `a`), the stage line (head, progress and next, the next in the
working colour when `who` is `you`; none when `stage` is missing, a view from an older backend, or its id is one the
card does not draw), a bar and the rollup (`2/5 done · 1 needs you · …`, where done is `merged`
plus `done` and the total leaves out `gone`), then one line per session: mark, repo (only when it is not the epic's)
and ref, title, CI and a word, with the `why` and `note` under a `needs` line and the `error` under a `failed` one.
It shows 6 lines, the most urgent states first, then `+N more: <tally>`, which unfolds the rest (mod-side, like
`fold_all`); in Done it shows only the tally. A double click on a tracked session's line sends `focus` with that
session's key. The TUI card has the same parts without the pill, the bar and the fold, its status reads `plan
ready: N sessions` and its hint line reads `p read & approve in its chat`. Its footer says `p epic chat`.

Notifications: a session that enters Needs you notifies once per cause, as a card does, titled `<epic label> >
<session label>: <why>`. A session whose `why` is `READY` does not: nothing of an epic is merged before its end. The
epic's card does not notify when only a session put it in Needs you; it does for its own causes. Its headline is the
plan sentence above while a plan waits, `epic finished` for its `ready` report, and for a `blocked` report the report's
first line (`ready to publish`, `your next step: merge #217, now on main`), or `agent is blocked` when it has none. The
`cause` of a `blocked` report whose first line starts with `ready to publish` is `publish:<plan rev>`, not
`report:blocked:<report time>`, so it notifies once per plan revision however often it is reported again; one that starts
with `your next step:` is `step:<that line>`, so the same step notifies once. The pan keeps
one ball per session, and the orchestrator's ball follows its own placement, not the rollup.

`auto` on a pick row with `requested`: `on` (label `auto`) when the engine will start it by itself; `held` when it
would but nothing auto-starts now (`auto: paused`, `auto: past 21:00` past wind-down, `auto: GitHub refuses` on a
rate limit, or `auto: <reason>` while a refused start waits for its next try, the reason cut to 40 characters; the
first that holds wins). It is null when `AUTO_REVIEW` is off, the engine is not `on`, or the PR's once-guard is
spent (a started review, see Reviews in herdr/README.md). On a tracked item that auto-started
it is `started` (label `auto`). The mod renders a pick row's `queue` as "⏳ <label>" when set, else "⏭ <label>" (`on`)
or "⏸ <label>" (`held`), before the kind (`pickMark`); on a card, an `auto` pill for `started` while `review` is null.

A hold ends when its condition clears (approval, draft to ready, feedback, re-request, or a newer needs report; on a
review-only stack a re-request on any layer counts, a push to any layer while a request is pending, or a layer added
since the hold, reason `stack grew`). The
card then says so in its note ("back from hold: <reason>"); `woke` is internal and not in the view.
`space` is the herdr-app space holding an hc row's session: the Octopilot space for a worker tab (session `tb…`),
or the session itself for an old-style session in its own space. Null for a herdr TUI row (its `w…:t…` tabs included). A remote focus selects the
space, then the tab.

Action:
```jsonc
{"id": "remove", "key": "Delete", "label": "remove",
 "confirm": "⚠ its agent is working -- press del again to remove owner/repo#12 (tab and worktree deleted, untracked)" /* null = no confirm; "workspace and worktree deleted" for a workspace session, "worktree kept" with none; never the unsaved-work warning, see remove below */,
 "args": ["repo", "question", "read_only"] /* investigate only */}
```
Row action ids (TUI key): `focus` (Enter), `peek` (v), `shell` (t), `browser` (o), `draft` (p, labelled "read & publish"), `plan` (p, labelled "epic chat", on every epic card), `go` (g), `no` (n),
`grant` (R, labelled "reset rounds": sets the rounds back to 0, then an agent-driven item's agent carries on while the others are reviewed again; a CAPPED row, or an epic card with a capped session, where it resets each of that epic's capped sessions and is absent otherwise),
`rereview` (e), `rebase` (b), `ack` (x), `detach` (z), `hold` / `unhold` (d; `park` / `unpark` are accepted aliases for `--action`),
`remove` (Del, or Shift+Backspace on a Mac). `hold` is not the same as the start `holds` (wind-down) below.
`browser` is in `actions` exactly when `url` is set, investigations included when they have a link; the mod opens `url` itself, the TUI opens the same URL.
`grant` runs `scan.sh reset-rounds <key>` (`scan.grant_rounds`): the rounds go back to 0, and an agent-driven item gets a queued prompt that resumes it.
An epic's orchestrator grants its own capped sessions with `scan.sh request --from <epic key> grant <key> -- <reason>`: the same reset, but the event carries `by` and `reason`, and the resumed agent is told who granted it. The card's `grant` is the user's and takes no reason.
While the orchestrator still decides on a capped child (epic.owned_caps), the child is `running` on the card with the note `round limit · the orchestrator decides` and does not notify; `grant` stays offered. `scan.sh epic-show <key>` marks it `"deciding": true`.
On an epic card it runs that for each child in `epic.children` whose `kind` is `CAPPED`, one call each, and only those; the confirm names them
(`press R again to reset the rounds of saas-backend#996, saas-backend#997 to 0/5 (their agents carry on)`). The mod draws `grant` on the epic card as a
`reset rounds` button, as it draws a CAPPED card's, and in the action bar. A child that fails is reported and the others still run:
the answer is `ok: false` with `rounds reset: <done>; not reset: <label (reason)>, …`.
The view's `remove` confirm is generic: the view is built without git. The mod's first Del press reads the warning with
`--action remove_warning <key>`, which runs nothing and answers `{"ok": true, "message": "<prompt>"}`. The prompt ends with
`: N uncommitted files and M unpushed commits will be lost`, or `: could not read its worktree: …` when git fails, or has no
such part when nothing would be lost. The mod arms that text; a read that fails, or answers `ok: false` (a dashboard older than
`remove_warning` answers `{"ok": false, "message": "unknown action remove_warning"}`), arms the generic confirm instead. A
press meanwhile cancels the read, and a repeated Del waits for it. The read has a 60 s timeout. The second press runs
`--action remove <key>`, which forces the removal and is logged as a `remove` event (the kitchen says "removed"), not as a
merged `cleanup`. A MERGED or RESTACK row is refused in both forms: `{"ok": false, "message": "…"}`.
`rebase` queues the request `rebase <key>`: the engine sends the item's agent the rebase prompt (a stack's agent the
stack one), whatever its review state or checks. It is in `actions` for a tracked fix item with a PR that is not held by
you, is not a MERGED, RESTACK, CLOSED, GONE, DONE or REBASE row, and has no rebase running (`rebase.state` is not
`running`); the PR does not have to need one. At most `REBASE_MAX_CONCURRENT` rebases run at once (2 by default), the
engine's own included, and a rebase also needs one of the `max_active` slots: with either missing the prompt is queued
and goes out when both are free, ahead of the REBASE rows. A rebase slot frees when its agent reports, or its row turns
STALLED. The engine refuses the request
(a `request-refused` event, and the card does not change) when the item has no live agent, or its rebase is already
running or queued.
`ack` on a read-only investigation's `ready`
report marks it read: it then goes to Done. So does `ack` on an epic's `ready` report.
`draft` is in `actions` for an item with a review draft, in any `review` state. It has no confirm and queues nothing:
`--action draft <key>` answers with the draft as markdown in `message` (`scan.sh draft <key>`): per drafted PR, bottom
to top, a `## #<pr> · Approve|Request changes · <commit> · N comments` heading (`no comments` for 0, ` · moved since
the draft` on a stale one) and the review body, then each inline comment under ``### `path:line` `` (`path:start-line`
for a range). The mod opens it in the reader dialog (`draftDialog`, 720 x 560) and the TUI in a full-screen reader.
`publish` is not a row action and is never in `actions`, so no bar button publishes without the draft on screen. The
reader sends `--action publish <key>` on `y` or its primary button (`Publish as your review`, or `Update the draft`
for a stale draft; neither while publishing, before the text has loaded, in the first 500 ms or on a held key). It
queues the request `publish <key>` and answers `queued 'publish <key>'`, with `: the PR moved, the agent updates the
draft first` after it for a stale draft. Refusals: `no review draft to publish` (no `review`, or not a PUBLISH row)
and `already publishing`. The remove confirm of an item with a draft ends `(…, untracked; its review draft is discarded)`.
Global ids: `refresh` (r), `pause` / `resume` (P), `investigate` (i), `prompter` (a). `toggle_done` (D) and
`fold_all` (C), folding and selection are mod-side only. The Done column is not shown unless the user toggles D; while
it is hidden the other columns take its width, and the D label shows "+N hidden" from `hidden`.

## Actions: `dashboard.sh --action <id> [key] [--arg name=value …]`

Runs the same code path as the TUI key (refusals, messages, wind-down rules). Prints one JSON line:
`{"ok": true, "message": "queued 'go …'"}`.
`go` past wind-down without `--arg confirmed=1` returns `{"ok": false, "kitchen": true, "holds": ["wind-down"], "message": "🍳 The kitchen is closed (16:00 to 06:00)"}`;
the mod shows the held-start dialog ("Start held") and re-sends with `confirmed=1`. Same for `investigate`.
`kitchen` means "held, needs a second press". Wind-down is the only hold.
At the cap (`header.slots >= max_active`) nothing is held: a go or investigate answers `ok: true` as above, the request
waits in the inbox and starts when a slot frees, and the pick row's card gets `queue`. The `go` action's `confirm` then
ends with ` (6/6 active: it starts when a slot frees)`. The dashboard never sends `(confirmed over cap)`; the engine
still takes it on a go or an investigation and starts it at once, without waiting for a slot.
The second press re-sends with `--arg confirmed=1 --arg holds=wind-down`, the names the dialog showed, and the request
gets the marker `(confirmed past wind-down)`. A name that is not a hold now (an older mod's `cap`) is ignored. If a
hold that was not shown has come up since, the answer is the held one again (`kitchen: true`, with the current
`holds`) and nothing is queued. `confirmed=1` alone is the older form: it confirms every hold that applies now.
`refresh` kicks the headless daemon (it must start a GitHub refresh within a second); with no daemon running
(view.json older than 15 s) it returns `{"ok": false, "message": "no headless dashboard running"}`.
Every call prints exactly one JSON line and exits 0, usage errors included. A row action on a row whose
action is refused (`v` with no live agent, `o` on an investigation) returns the TUI's refusal message, `ok: false`.
Focus/peek/shell on hc rows may be done by the mod directly with `run()` using `session`/`pane`/`path`, but
`--action` must also work for them (and is the only way for herdr rows).
A row action takes the key of an epic's folded session as it takes a card's: `--action focus <session key>`.
`plan <key>` (an epic card; else the refusal `not an epic card`) shows the epic's own chat, starting it when it is
not running: a popup under hc (`terminal.peek`), its tab focused under the herdr TUI. It types nothing, approves
nothing and queues nothing. A chat it starts opens on the plan when one waits, else on where the epic stands. Its
answers:

| | answer |
|---|---|
| the chat was running | `chat of <label> opened` |
| it started it, a plan waits | `opening the chat of <label>: it shows the plan in a moment` |
| it started it, no plan waits | `opening the chat of <label>: it shows where it stands in a moment` |
| `--arg open=0` (nothing is shown) | `chat of <label> started`, or `chat of <label> is running` |
| it failed, `ok: false` | `could not open the chat of <label>: <error>` |
| it runs but did not come up, `ok: false` | `chat of <label> is running, but it could not be shown` |

## Speech and chat (scan.py)

The prompter and the code agent are started by open-gui.sh with `claude --session-id <uuid>` (or
`claude --resume <uuid>` for a recorded session) and labelled `octopilot.session=<uuid>`. The transcript is found from the claude running in the
terminal: `hc get <t> --json` gives `foreground.pid` (when `foreground.name` is
`claude`, or the basename of `foreground.argv[0]` is: macOS herdr-core names a claude by
its version), `~/.claude/sessions/<pid>.json` gives its `sessionId` (used only when its
`pid` matches, and its `procStart` when it matches the process's start: /proc/<pid>/stat,
or `ps -o lstart=` in UTC and the C locale where there is no /proc), and the transcript is
`~/.claude/projects/*/<sessionId>.jsonl`. A `/clear` starts a new session, so this
follows it; the `octopilot.session` label is only the fallback when no claude is in
the foreground (a live session with no transcript yet gives none, not the stale
label). There is no guess from the terminal's folder (other claude sessions, the
user's own included, may run in the prompter's folder). The chat reports the session it read; with `--after`, a session
that changed (unknown anchor, or no transcript yet) answers `"reset": true`.

- `scan.sh speech --json` → `{"agent": "hc:t7", "terminal": "t7", "status": "working|blocked|idle|offline",
  "paused": false, "text": "- <engine line>\n- …", "at": "<ISO>", "seq": 41}`
  (`text` and `at` are `header.engine.last`'s lines as `- ` bullets and its time. `working` while the engine acts,
  `blocked` for a hung run, `offline` with no view or the engine off. `seq` is a CRC-32 of `at` and the text: it
  changes whenever they do).
- `scan.sh chat --json [--after <id>] [--limit 50]` → `{"terminal": "t8", "session": "<uuid>", "status": "…",
  "blocked": {"kind": "permission|question|auth", "msg": "…"} | null, "reset": false,
  "messages": [{"id": "<transcript uuid>", "role": "user|assistant", "text": "markdown", "at": "<ISO>", "tools": ["Bash: $A status"]}]}`.
  Messages are what a person typed (user), and assistant turns: text blocks joined, tool calls in `tools`.
  Harness entries (tool results, meta, command output, notifications, compaction summaries) are not messages;
  `<hc …>…</hc>` is shown unwrapped; an image alone reads `[image]`.
  - Without `--after`: the newest `--limit` messages.
  - With `--after <id>`: the anchor message first, then up to `limit` newer ones, so the mod updates by id.
    The anchor is included even when nothing follows it (an assistant turn still being written keeps its id).
  - An anchor that is not in the transcript (a new session after `/clear`): the newest `limit`, with `"reset": true`.
  - Only the last 5 MB of a transcript is parsed; an older anchor is found by streaming the file.
- `scan.sh chat-send <text…>` → types it into the prompter (`hc send … -- <text>`), `{"ok": true}`.
  Exit 4 (`{"ok": false, "error": "agent_blocked"}`) when the prompter is blocked on a prompt; exit 3 when none runs.
- `scan.sh chat-keys <keys…>` → `hc keys` to the prompter, only while it is blocked (answering permission prompts:
  `1`, `2`, `esc`). Exit 4 `{"ok": false, "error": "prompter is not blocked"}` otherwise; exit 3 when none runs.
- `--json` is accepted; the output is always JSON. Under the TUI backend, or with nothing running, speech and chat
  report `"status": "offline"` and no text or messages.
