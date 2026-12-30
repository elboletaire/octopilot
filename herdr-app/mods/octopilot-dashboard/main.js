// The Octopilot dashboard: draws view.json and sends the actions it asks for.
// The backend decides what each row may do; dashboard.sh --action runs them.
// With props.dialog, the same mod is the kitchen alert or the investigate form.

import { View } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle, InputState } from "gpui-base";
import {
  exec, readTextFile, watchFolder, nextCommand, checking, home, props, shared,
  openOverlay, closeOverlay, notify, theme, window, focused, panes, spaces, run, terminals,
} from "herdr";
import {
  CONFIRM_MS, FLASH_MS, KITCHEN_S, GLOBAL_KEYS, ROW_KEYS, arrange, resolveSel,
  entryOf, stepSel, jumpSel, keyName, actionKey, parseAnswer, confirmArgs, slugOf, isRepoKey, viewError, isStale,
  ownPane, shownTab, keyboardFree, remoteSteps, DRAFT_GRACE_MS, canPublish, childEntry, chatTerminal, chatBackendRefusal,
} from "./model.js";
import {
  header, paused, column, pickPanel, activityPanel, notesRow, statusLine, actionBar,
  globalActions, emptyState,
} from "./parts.js";
import { kitchenDialog, investigateDialog, draftDialog } from "./dialogs.js";
import { machineCache, addressOn, machineOfAddress } from "./machine.js";

const MOD = "octopilot-dashboard";
// The name open-gui.sh gives this pane when props.pane_name is not given (pane.rename).
const PANE_NAME = "octopilot-dashboard";
const PROMPTER_AGENT = "octopilot-prompter";
const UNKNOWN_MACHINE = "The Octopilot's machine is not known yet; try again in a moment.";
// Rows whose action, on a remote space, herdr-app does itself (see remoteAction).
const REMOTE_ROW = new Set(["focus", "peek", "shell"]);
const WEB_URL = /^https?:\/\//;
// view.json is also read on a timer, besides the folder watch, in case a watch is lost.
const POLL_MS = 2000;
// How long a peek this pane opened is watched for its close before giving up.
const PEEK_WATCH_MS = 10 * 60 * 1000;
// A remote epic chat is looked for every CHAT_POLL_MS, CHAT_POLLS times, while it boots.
const CHAT_POLL_MS = 500;
const CHAT_POLLS = 20;
const NAV = { j: 1, down: 1, k: -1, up: -1, pagedown: 10, pageup: -10 };
// Width and height of the dialogs that are not the default 440 x 260.
const DIALOG_SIZE = { investigate: [520, 340], draft: [720, 560] };

// dashboard.sh under the GUI's backend (hc) and this mod's state dir. herdr's exec()
// has no env option, so env(1) sets them; OCTOPILOT_STATE_DIR only when one was given,
// else dashboard.sh's own default (XDG) applies.
function dashboardArgv(dir, stateDir, argv) {
  const env = ["OCTOPILOT_BACKEND=hc", `OCTOPILOT_DIR=${dir}`];
  if (stateDir) env.push(`OCTOPILOT_STATE_DIR=${stateDir}`);
  return ["env", ...env, `${dir}/dashboard.sh`, ...argv];
}

// The prompter's terminal on the machine `on` (null here), when one runs.
function prompterTerminal(on) {
  return terminals().find((x) => x.labels?.["octopilot.agent"] === PROMPTER_AGENT && machineOfAddress(x.address) === on);
}

// A link opened on this computer, the way its platform opens one.
function opener(url, platform) {
  if (platform === "macos") return ["open", [url]];
  if (platform === "windows") return ["rundll32", ["url.dll,FileProtocolHandler", url]];
  return ["xdg-open", [url]];
}

// One dashboard.sh --action, read from its one-line JSON answer, on the octopilot's machine (on).
// remove gets the TUI's 400 s, and plan 150 s, since hc may hold its send for an unsent draft;
// everything else is quick (remove_warning only reads git: 60 s).
async function runAction(on, dir, stateDir, id, key, args = {}) {
  const argv = ["--action", id];
  if (key) argv.push(key);
  for (const [name, value] of Object.entries(args)) argv.push("--arg", `${name}=${value}`);
  const timeout = (id === "remove" ? 400 : id === "plan" ? 150 : 60) * 1000;
  try {
    const [cmd, ...cmdArgs] = dashboardArgv(dir, stateDir, argv);
    const r = await exec(cmd, cmdArgs, { timeout, on });
    if (r.code !== 0 && !r.stdout.trim()) return { ok: false, kitchen: false, message: r.stderr.trim() || `exit ${r.code}` };
    return parseAnswer(r.stdout);
  } catch (e) {
    return { ok: false, kitchen: false, message: String(e?.message ?? e) };
  }
}

export default class OctopilotDashboard extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.handle = cx.focus_handle();
    if (p.dialog) return this.initDialog(p, cx);
    // A fixture file stands in for view.json (a test layout): no folder watch.
    this.fixture = p.fixture ?? null;
    this.machineOf = machineCache();
    this.view = null;
    this.raw = null;
    this.error = null;
    this.sel = null;
    this.showDone = false;
    this.expanded = new Set();
    this.epicOpen = new Set();   // the epic cards whose session lines are all open
    this.pending = null;   // an armed confirm: { id, key, text, until }
    this.prior = null;     // the press armed before the one being handled
    this.held = false;     // the key being handled is auto-repeating
    this.asking = null;    // a Del prompt being read: { key, seq }, see askRemove
    this.askSeq = 0;       // bumped by a press that cancels the prompt being read
    this.flash = null;     // { text, ok, at }
    this.peeking = null;   // the peek this pane opened, until focus comes back: see followPeek
    this.chatOpening = new Set();   // the epic keys whose remote chat is being looked for: see openChat
    this.tabShown = null;  // whether this pane's tab was the shown one on the last tick: see followTab
    this.scrolls = {
      running: ScrollHandle.new(), needs: ScrollHandle.new(), hold: ScrollHandle.new(),
      done: ScrollHandle.new(), pick: ScrollHandle.new(),
    };
    if (checking()) return;
    cx.timer.every(1000, (cx) => {
      this.followPeek();
      this.followTab();
      if (window()?.visible !== false) cx.notify();   // the clock and the ages
    });
    cx.timer.every(POLL_MS, (cx) => {
      if (window()?.visible !== false) this.reload(cx);
    });
    cx.spawn((cx) => this.reload(cx));
    if (!this.fixture) this.watchState(cx);
    cx.spawn(async (cx) => {
      for (;;) {
        const command = await nextCommand();
        if (command === "focus") this.takeFocus();
        cx.notify();
      }
    });
  }

  close() {
    this.closed = true;
    this.watch?.cancel();
  }

  // The machine of this copy's space: null here, a name when remote, undefined while not known
  // yet. Fixtures are always local. A dialog copy has the same props, so it finds the same pane.
  machine() {
    if (this.fixture) return null;
    return this.machineOf(panes(), spaces(), { mod: MOD, name: props()?.pane_name ?? PANE_NAME });
  }

  // Where this copy's octopilot is, on its machine (`on`, null here): the code dir, the state dir
  // (null: dashboard.sh's own default), view.json. A remote space has only its props: home() and
  // shared paths are this computer's. `missing` says what the props lack, else null. `unknown`:
  // the machine is not known yet, so nothing is read or sent.
  where() {
    const p = props() ?? {};
    const on = this.machine();
    if (on === undefined) {
      return { on, unknown: true, dir: null, stateExplicit: null, stateDir: null, viewFile: null, missing: null };
    }
    if (on) {
      const missing = !p.dir ? `no octopilot dir for ${on}` : !p.state_dir ? `no octopilot state dir for ${on}` : null;
      return {
        on, unknown: false, dir: p.dir ?? null, stateExplicit: p.state_dir ?? null, stateDir: p.state_dir ?? null,
        viewFile: p.state_dir ? `${p.state_dir}/view.json` : null, missing,
      };
    }
    const dir = p.dir ?? shared("octopilot.dir") ?? `${home()}/src/octopilot`;
    // Only an explicit state dir is passed to the actions; unset, their default applies.
    const stateExplicit = p.state_dir ?? shared("octopilot.state_dir") ?? null;
    const stateDir = stateExplicit ?? `${home()}/.local/state/octopilot`;
    return {
      on, unknown: false, dir, stateExplicit, stateDir, viewFile: this.fixture ?? `${stateDir}/view.json`, missing: null,
    };
  }

  watchState(cx) {
    cx.spawn(async (cx) => {
      for (;;) {
        if (this.closed) return;
        // A folder on another machine cannot be watched from here: the poll reads it instead.
        if (this.machine() !== null) {
          await cx.sleep(POLL_MS);
          continue;
        }
        let watch;
        try {
          watch = watchFolder(this.where().stateDir);
          this.watch = watch;
          await watch;
        } catch {
          return;   // the poll carries on alone
        }
        await this.reload(cx);
      }
    });
  }

  async reload(cx) {
    const w = this.where();
    // Not known yet: the read waits for the next tick.
    if (w.unknown) return;
    if (w.missing) {
      this.raw = null;
      this.view = null;
      this.error = w.missing;
      cx.notify();
      return;
    }
    let text;
    try {
      text = await readTextFile(w.viewFile, { on: w.on });
    } catch (e) {
      this.error = String(e?.message ?? e);
      cx.notify();
      return;
    }
    if (text === this.raw) return;
    this.raw = text;
    this.error = null;
    if (text == null) {
      this.view = null;
    } else {
      let next;
      try {
        next = JSON.parse(text);
      } catch {
        next = null;
      }
      const bad = next ? viewError(next) : "view.json is not valid JSON yet";
      // A bad write keeps the last good view on screen, with the reason.
      if (bad) {
        this.error = bad;
      } else {
        next.kitchen = (next.kitchen ?? []).filter((k) => k.text);
        this.view = next;
      }
    }
    cx.notify();
  }

  // ---- dialogs: this mod opened with props.dialog ----

  initDialog(p, cx) {
    this.machineOf = machineCache();
    this.openedAt = Date.now();
    this.busy = false;
    this.readOnly = false;
    this.error = null;
    this.left = KITCHEN_S;
    this.repo = InputState.new({ placeholder: "owner/repo or name" });
    this.question = InputState.new({ placeholder: "what should it look into?" });
    this.repo.on("submit", () => this.question.focus());
    this.question.on("submit", (_e, cx) => this.investigateSubmit(cx));
    if (p.dialog === "kitchen") {
      cx.timer.every(1000, (cx) => {
        this.left -= 1;
        if (this.left <= 0) closeOverlay(p.overlay);
        else cx.notify();
      });
    }
    this.handle.focus();
    if (p.dialog === "investigate") this.repo.focus();
    if (p.dialog === "draft") {
      this.readDraft(cx);
      // The publish button and y appear once the grace period is over, without a press to redraw them.
      cx.timer.after(DRAFT_GRACE_MS, (cx) => cx.notify());
    }
  }

  // The draft's markdown, read on the octopilot's machine when the reader opens.
  readDraft(cx) {
    const p = props();
    const on = this.machine();
    this.draftText = null;
    this.draftError = null;
    if (on === undefined) {
      this.draftError = UNKNOWN_MACHINE;
      return;
    }
    cx.spawn(async (cx) => {
      const res = await runAction(on, p.dir, p.state_dir, "draft", p.key);
      if (res.ok) this.draftText = res.message;
      else this.draftError = res.message || "could not read the draft";
      cx.notify();
    });
  }

  // The reader's y: the draft is loaded, not being published, and no press is in flight.
  draftPublishable() {
    return canPublish({
      review: props()?.review, loaded: this.draftText != null, busy: this.busy, openedAt: this.openedAt, now: Date.now(),
    });
  }

  // The reader's keys: y publishes after the grace period, o opens the PR. A held key does nothing.
  draftKey(name, cx) {
    if (name === "y" && this.draftPublishable()) this.draftPublish(cx);
    else if (name === "o") this.openPr(cx);
  }

  // Queues `publish <key>` and closes the reader; the answer (queued or refused) is a notice.
  draftPublish(cx) {
    const p = props();
    if (!this.draftPublishable()) return;
    const on = this.machine();
    if (on === undefined) {
      notify({ title: "Octopilot", body: UNKNOWN_MACHINE, level: "error" });
      return;
    }
    this.busy = true;
    cx.spawn(async () => {
      const res = await runAction(on, p.dir, p.state_dir, "publish", p.key);
      notify({
        title: "Octopilot", body: res.message || (res.ok ? "queued" : "failed"), level: res.ok ? "success" : "error",
      });
      closeOverlay(p.overlay);
    });
  }

  openPr(cx) {
    const url = props()?.url;
    if (!WEB_URL.test(url ?? "")) return;
    const [cmd, args] = opener(url, window()?.platform);
    cx.spawn(async () => {
      try {
        await exec(cmd, args, { timeout: 15000 });
      } catch (e) {
        notify({ title: "Octopilot", body: String(e?.message ?? e), level: "error" });
      }
    });
  }

  openDialog(kind, extra) {
    const [width, height] = DIALOG_SIZE[kind] ?? [440, 260];
    const w = this.where();
    return openOverlay({
      mod: MOD, kind: "dialog", width, height,
      props: {
        dialog: kind, dir: w.dir, state_dir: w.stateExplicit, pane_name: props()?.pane_name ?? PANE_NAME, ...extra,
      },
    });
  }

  dialogKey(e, cx) {
    // A held or just-opened g is a leftover press, not a decision.
    if (e.is_held) return;
    const name = keyName(e);
    if (props()?.dialog === "draft") return this.draftKey(name, cx);
    if (props()?.dialog !== "kitchen") return;
    if (name === "g" && Date.now() - this.openedAt >= 500) this.kitchenStart(cx);
    else if (name === "n") this.dialogClose();
  }

  dialogClose() {
    closeOverlay(props().overlay);
  }

  kitchenStart(cx) {
    const p = props();
    if (this.busy) return;
    const on = this.machine();
    if (on === undefined) {
      notify({ title: "Octopilot", body: UNKNOWN_MACHINE, level: "error" });
      return;
    }
    this.busy = true;
    cx.spawn(async () => {
      const res = await runAction(on, p.dir, p.state_dir, p.action, p.key, confirmArgs(p.args, p.holds));
      // A hold that came up since the alert opened is shown again, not sent.
      if (res.kitchen) {
        this.openDialog("kitchen", { action: p.action, key: p.key, args: p.args, message: res.message, holds: res.holds });
        closeOverlay(p.overlay);
        return;
      }
      notify({
        title: "Octopilot", body: res.message || (res.ok ? "started" : "failed"),
        level: res.ok ? "success" : "error",
      });
      closeOverlay(p.overlay);
    });
  }

  investigateSubmit(cx) {
    const p = props();
    const repo = this.repo.value().trim();
    const question = this.question.value().trim();
    if (!repo || !question) {
      this.error = "a repo and a question are needed";
      cx.notify();
      return;
    }
    if (this.busy) return;
    const on = this.machine();
    if (on === undefined) {
      this.error = UNKNOWN_MACHINE;
      cx.notify();
      return;
    }
    this.busy = true;
    const args = { repo, question, read_only: this.readOnly ? 1 : 0 };
    cx.spawn(async (cx) => {
      const res = await runAction(on, p.dir, p.state_dir, p.action, null, args);
      if (res.kitchen) {
        this.openDialog("kitchen", { action: p.action, args, message: res.message, holds: res.holds });
        closeOverlay(p.overlay);
      } else if (res.ok) {
        notify({ title: "Octopilot", body: res.message, level: "success" });
        closeOverlay(p.overlay);
      } else {
        this.busy = false;
        this.error = res.message || "investigate failed";
        cx.notify();
      }
    });
  }

  // ---- state ----

  arr() {
    return arrange(this.view, { showDone: this.showDone, expanded: this.expanded });
  }

  anyCollapsed(view) {
    return (view.pick ?? []).some((g) => !this.expanded.has(g.repo));
  }

  doneLabel(view) {
    const hidden = view.columns.find((c) => c.id === "done")?.hidden ?? 0;
    if (this.showDone) return "hide done";
    return hidden ? `show done (+${hidden} hidden)` : "show done";
  }

  select(sel, cx) {
    this.sel = sel;
    this.reveal();
    cx.notify();
  }

  // Scroll the selected card or row into view. Only on a key or a click: the
  // scroll request would undo a manual scroll if it ran on every redraw.
  reveal() {
    if (!this.view) return;
    const arr = this.arr();
    for (const c of arr.columns) {
      const i = c.shown.findIndex((e) => e.key === this.sel);
      if (i >= 0) this.scrolls[c.id].scroll_to_item(i);
    }
    const r = arr.tree.findIndex((l) => l.key === this.sel);
    if (r >= 0) this.scrolls.pick.scroll_to_item(r);
  }

  say(text, ok, cx) {
    this.flash = { text, ok, at: Date.now() };
    cx.timer.after(FLASH_MS, (cx) => cx.notify());
    cx.notify();
  }

  // Every press starts here: an armed confirm belongs to the press before this one. A press
  // cancels a Del prompt still being read, except a Del (a repeat of it, see askRemove).
  begin(name) {
    this.prior = this.pending;
    this.pending = null;
    this.held = false;
    this.handle.focus();
    if (name !== "delete") this.askSeq += 1;
  }

  toggleRepo(slug) {
    if (this.expanded.has(slug)) this.expanded.delete(slug);
    else this.expanded.add(slug);
  }

  toggleAll(cx) {
    if (this.anyCollapsed(this.view)) for (const g of this.view.pick ?? []) this.expanded.add(g.repo);
    else this.expanded.clear();
    cx.notify();
  }

  toggleEpic(key, cx) {
    if (this.epicOpen.has(key)) this.epicOpen.delete(key);
    else this.epicOpen.add(key);
    cx.notify();
  }

  // A double click on a session line of an epic: the same route as a focus on a row.
  focusChild(e, child, cx) {
    this.begin();
    const on = this.machine();
    if (on) return this.remoteAction("focus", childEntry(e, child), on, cx);
    this.perform("focus", child.key, {}, cx);
  }

  toggleDone(cx) {
    this.showDone = !this.showDone;
    cx.notify();
  }

  // h/l on the pick tree: l opens a repo, then steps into it; h closes it, or
  // from a row closes its repo and goes to the header.
  treeStep(d, arr, cx) {
    const repo = isRepoKey(this.sel) ? slugOf(this.sel) : null;
    if (d > 0) {
      if (!repo) return;
      if (!this.expanded.has(repo)) {
        this.expanded.add(repo);
      } else {
        const next = arr.tree[arr.tree.findIndex((l) => l.key === this.sel) + 1];
        if (next?.kind === "row") this.sel = next.key;
        this.reveal();
      }
    } else if (repo && !this.expanded.has(repo)) {
      this.select(jumpSel(arr, this.sel, -1), cx);
      return;
    } else if (!repo) {
      const header = arr.repoOf[this.sel];
      this.expanded.delete(slugOf(header));
      this.sel = header;
      this.reveal();
    } else {
      this.expanded.delete(repo);
    }
    cx.notify();
  }

  // ---- keys and presses ----

  key(e, cx) {
    const name = keyName(e);
    this.begin(name);
    this.held = Boolean(e.is_held);
    if (!name || !this.view) return;
    if (this.handleKey(name, cx)) cx.stop_propagation();
  }

  // -> whether the key was one this view answers to.
  handleKey(name, cx) {
    const view = this.view;
    const arr = this.arr();
    // The cursor may sit off the rows between a refocus and the next render: settle it first.
    this.sel = resolveSel(this.sel, arr);
    const repo = isRepoKey(this.sel) ? slugOf(this.sel) : null;
    const entry = entryOf(view, this.sel);
    if (NAV[name]) return this.select(stepSel(arr, this.sel, NAV[name]), cx), true;
    if (name === "h" || name === "left" || name === "l" || name === "right") {
      const d = name === "l" || name === "right" ? 1 : -1;
      if (repo || arr.repoOf[this.sel]) this.treeStep(d, arr, cx);
      else this.select(jumpSel(arr, this.sel, d), cx);
      return true;
    }
    if (name === "C") return this.toggleAll(cx), true;
    if (name === "D") return this.toggleDone(cx), true;
    if (name === "space" && repo) return this.toggleRepo(repo), cx.notify(), true;
    if (name === "enter" && repo) return this.toggleRepo(repo), cx.notify(), true;
    if (name === "space" && arr.repoOf[this.sel]) {
      // Collapse the row's repo and put the cursor on its header.
      this.expanded.delete(slugOf(arr.repoOf[this.sel]));
      this.sel = arr.repoOf[this.sel];
      this.reveal();
      cx.notify();
      return true;
    }
    if (entry) {
      const action = entry.actions.find((a) => actionKey(a.key) === name);
      if (action) return this.act(action, entry, cx), true;
      if (ROW_KEYS.includes(name)) {
        this.say(name === "enter" ? "no session for this row" : `${name}: not available for this row`, false, cx);
        return true;
      }
    } else if (repo && ROW_KEYS.includes(name)) {
      this.say("select a row, not a repo header", false, cx);
      return true;
    }
    const ids = GLOBAL_KEYS[name];
    const global = ids && (view.global_actions ?? []).find((a) => ids.includes(a.id));
    if (global) return this.act(global, null, cx), true;
    return false;
  }

  // A press on a button, or a double click, goes through the same path as a key.
  press(action, entry, cx) {
    this.begin();
    this.act(action, entry, cx);
  }

  pickEntry(key, clicks, cx) {
    this.begin();
    if (clicks < 2) return this.select(key, cx);
    this.sel = key;
    if (isRepoKey(key)) return this.toggleRepo(slugOf(key)), cx.notify();
    const entry = entryOf(this.view, key);
    const focus = entry?.actions.find((a) => a.id === "focus");
    if (focus) this.act(focus, entry, cx);
    else this.say("no session for this row", false, cx);
  }

  act(action, entry, cx) {
    const key = entry?.key ?? null;
    if (action.id === "toggle_done") return this.toggleDone(cx);
    if (action.id === "fold_all") return this.toggleAll(cx);
    if (action.id === "investigate" && action.args?.length) {
      if (this.where().unknown) return this.say(UNKNOWN_MACHINE, false, cx);
      this.openDialog("investigate", { action: action.id });
      return;
    }
    // A key held down must not repeat an action: only navigation repeats.
    if (this.held) return;
    // The reader is the one way to publish: p opens it, and y in it publishes.
    if (action.id === "draft") {
      const w = this.where();
      if (this.fixture && !w.stateExplicit) return this.say("Fixture mode: nothing was sent.", false, cx);
      if (w.unknown) return this.say(UNKNOWN_MACHINE, false, cx);
      return this.openDialog("draft", {
        key, label: entry.label, title: entry.title, url: entry.url, review: entry.review,
      });
    }
    const prior = this.prior;
    const armed = prior && Date.now() < prior.until && prior.id === action.id && prior.key === key;
    // Del's prompt names the unsaved work, which only the octopilot's machine can read.
    if (action.id === "remove" && !armed) return this.askRemove(action, entry, cx);
    if (action.confirm && !armed) {
      this.pending = { id: action.id, key, text: action.confirm, until: Date.now() + CONFIRM_MS };
      cx.timer.after(CONFIRM_MS, (cx) => cx.notify());
      cx.notify();
      return;
    }
    // On a remote space the prompter is peeked here and the plan request is typed on the machine.
    if (action.id === "plan") return this.planAction(entry, cx);
    // A row's link opens on this computer, where the person is, not on the octopilot's machine.
    if (action.id === "browser" && entry?.url && WEB_URL.test(entry.url) && entry.actions?.some((a) => a.id === "browser")) {
      return this.openUrl(entry.url, cx);
    }
    // On a remote space the viewer's herdr does these: dashboard.sh would drive that machine's window.
    const on = REMOTE_ROW.has(action.id) || action.id === "prompter" ? this.machine() : null;
    if (on) return this.remoteAction(action.id, entry, on, cx);
    this.perform(action.id, key, {}, cx);
  }

  // Opens the prompter on the machine of this copy's space (a remote one: peeked here) and types the
  // plan request into it, `open=0`, so the machine's own peek is not repeated. Nothing is approved.
  // An epic with its own chat (epic.chat) opens that instead, on a remote space.
  planAction(entry, cx) {
    const on = this.machine();
    if (!on) return this.perform("plan", entry.key, {}, cx);
    const w = this.where();
    if (w.missing) return this.say(w.missing, false, cx);
    if (entry.epic?.chat) return this.openChat(entry, entry.epic.chat.agent, on, w, cx);
    const t = prompterTerminal(on);
    if (t) {
      this.watchPeek();
      run("terminal.peek", { terminal: t.address });
    }
    return this.perform("plan", entry.key, { open: "0" }, cx);
  }

  // The remote epic chat: the plan action starts it on the machine (open=0), and its answer comes
  // first. Then its terminal is peeked here. It may still be booting, so it is looked for 10 s at
  // most; a second press meanwhile does not look again.
  openChat(entry, agent, on, w, cx) {
    if (this.fixture && !w.stateExplicit) return this.say("Fixture mode: nothing was sent.", false, cx);
    if (w.unknown) return this.say(UNKNOWN_MACHINE, false, cx);
    const refused = chatBackendRefusal(entry, on);
    if (refused) return this.say(refused, false, cx);
    if (this.chatOpening.has(entry.key)) return this.say(`the chat of ${entry.label} is already opening`, true, cx);
    this.chatOpening.add(entry.key);
    cx.spawn(async (cx) => {
      try {
        const res = await runAction(w.on, w.dir, w.stateExplicit, "plan", entry.key, { open: "0" });
        if (res.kitchen) this.openDialog("kitchen", { action: "plan", key: entry.key, args: { open: "0" }, message: res.message, holds: res.holds });
        else if (!res.ok) this.say(res.message || "failed", false, cx);
        else {
          let t = chatTerminal(terminals(), on, agent);
          for (let i = 0; i < CHAT_POLLS && !t; i += 1) {
            await cx.sleep(CHAT_POLL_MS);
            t = chatTerminal(terminals(), on, agent);
          }
          if (t) {
            this.watchPeek();
            run("terminal.peek", { terminal: t.address });
            this.say(res.message || "done", true, cx);
          } else this.say(`the chat of ${entry.label} is starting: press p again`, true, cx);
        }
      } finally {
        this.chatOpening.delete(entry.key);
        cx.notify();
      }
    });
  }

  // Focus, peek, shell and the prompter on a remote machine, through this viewer's herdr-app with
  // the machine's ids. Only hc rows have their agent in herdr-app; a herdr TUI row lives there.
  remoteAction(id, entry, on, cx) {
    if (id === "prompter") {
      const t = prompterTerminal(on);
      if (!t) return this.say(`no prompter running on ${on}`, false, cx);
      this.watchPeek();
      run("terminal.peek", { terminal: t.address });
      return this.say("prompter opened", true, cx);
    }
    if (entry?.backend !== "hc") return this.say(`this row lives in the herdr TUI on ${on}`, false, cx);
    if (!entry.session) return this.say("no session for this row", false, cx);
    if (id === "peek") {
      if (!entry.pane) return this.say("no live agent for this row", false, cx);
      this.watchPeek();
      run("terminal.peek", { terminal: addressOn(on, entry.pane) });
      return this.say("peeked", true, cx);
    }
    if (id === "shell" && !entry.path) return this.say("no worktree for this row", false, cx);
    const steps = remoteSteps(id, entry, on);
    if (steps.length === 0) return this.say("no space for this row", false, cx);
    for (const step of steps) run(step.cmd, step.args);
    return this.say(id === "focus" ? "focused" : "new tab opened", true, cx);
  }

  openUrl(url, cx) {
    if (this.fixture) return this.say("Fixture mode: nothing was sent.", false, cx);
    const [cmd, args] = opener(url, window()?.platform);
    cx.spawn(async (cx) => {
      let res;
      try {
        const r = await exec(cmd, args, { timeout: 15000 });
        res = r.code === 0 ? { ok: true, message: "opened in the browser" }
          : { ok: false, message: r.stderr.trim() || `exit ${r.code}` };
      } catch (e) {
        res = { ok: false, message: String(e?.message ?? e) };
      }
      this.say(res.message, res.ok, cx);
      cx.notify();
    });
  }

  perform(id, key, args, cx) {
    const w = this.where();
    // A fixture with no state dir of its own must never act on the live octopilot.
    if (this.fixture && !w.stateExplicit) return this.say("Fixture mode: nothing was sent.", false, cx);
    if (w.unknown) return this.say(UNKNOWN_MACHINE, false, cx);
    if (w.missing) return this.say(w.missing, false, cx);
    if (id === "peek" || id === "prompter" || (id === "plan" && args.open !== "0")) this.watchPeek();
    cx.spawn(async (cx) => {
      const res = await runAction(w.on, w.dir, w.stateExplicit, id, key, args);
      if (res.kitchen) this.openDialog("kitchen", { action: id, key, args, message: res.message, holds: res.holds });
      else this.say(res.message || (res.ok ? "done" : "failed"), res.ok, cx);
      cx.notify();
    });
  }

  // Del's first press reads the unsaved-work warning on the octopilot's machine (--action
  // remove_warning). An older dashboard refuses that id, and a failed read gives no prompt: then
  // the generic confirm is armed. A press meanwhile cancels the read; a repeated Del waits for it.
  askRemove(action, entry, cx) {
    const w = this.where();
    if (this.fixture && !w.stateExplicit) return this.say("Fixture mode: nothing was sent.", false, cx);
    if (w.unknown) return this.say(UNKNOWN_MACHINE, false, cx);
    if (w.missing) return this.say(w.missing, false, cx);
    const key = entry.key;
    if (this.asking?.key === key && this.asking.seq === this.askSeq) return this.say("reading worktree…", true, cx);
    this.askSeq += 1;
    const seq = this.askSeq;
    this.asking = { key, seq };
    this.say("reading worktree…", true, cx);
    cx.spawn(async (cx) => {
      const res = await runAction(w.on, w.dir, w.stateExplicit, "remove_warning", key);
      if (seq !== this.askSeq) return;   // a press meanwhile cancelled this read
      this.asking = null;
      const text = res.ok && res.message ? res.message : action.confirm;
      this.pending = { id: action.id, key, text, until: Date.now() + CONFIRM_MS };
      cx.timer.after(CONFIRM_MS, (cx) => cx.notify());
      cx.notify();
    });
  }

  // A peek over the tab takes the keyboard from this pane, and closing it does not
  // send "focus" back (only a popup does). Note where the press came from.
  watchPeek() {
    const f = focused();
    if (!f?.pane) return;
    this.peeking = { since: Date.now(), pane: f.pane, tab: f.tab, before: f.terminal, terminal: null };
  }

  // On the clock tick: once the peek is closed and the focus is still in this pane's tab
  // (here, or on nothing), take the keyboard back, once. Another pane focused by the user stays.
  followPeek() {
    const w = this.peeking;
    if (!w) return;
    if (Date.now() - w.since > PEEK_WATCH_MS) {
      this.peeking = null;
      return;
    }
    const f = focused();
    if (!f) return;
    // The peek's terminal is the first one focused after the press.
    if (!w.terminal) {
      if (f.terminal && f.terminal !== w.before) w.terminal = f.terminal;
      return;
    }
    if (f.terminal === w.terminal) return;
    const back = f.tab === w.tab && (f.pane === w.pane || (f.pane === null && f.terminal === null));
    if (!back) return;
    this.peeking = null;
    this.takeFocus();
  }

  // On the clock tick: when this pane's tab becomes the shown one, take the keyboard, once,
  // unless a terminal or another pane of that tab has it.
  followTab() {
    const me = ownPane(panes(), MOD, props()?.pane_name ?? PANE_NAME);
    const shown = me !== null && me.tab === shownTab(spaces());
    const was = this.tabShown;
    this.tabShown = shown;
    if (shown && was !== true && keyboardFree(focused(), me.pane)) this.takeFocus();
  }

  // Every refocus (peek closed, "focus", tab shown) lands on a valid cursor: the old row
  // while it exists, else the first one. h/l need that; j/k would recover on their own.
  takeFocus() {
    if (this.view) this.sel = resolveSel(this.sel, this.arr());
    this.handle.focus();
  }

  // ---- render ----

  render(cx) {
    const t = theme();
    const p = props() ?? {};
    if (p.dialog === "kitchen") return kitchenDialog(this, t, p);
    if (p.dialog === "investigate") return investigateDialog(this, t);
    if (p.dialog === "draft") return draftDialog(this, t, p);
    const now = Date.now();
    const root = v_flex().id("octopilot-dashboard").track_focus(this.handle)
      .on_key_down((e, cx) => this.key(e, cx)).size_full().min_h(0).overflow_hidden().p(14).gap(10)
      .bg(t.background).text_color(t.foreground).text_size(12.5);
    const { view } = this;
    if (!view) return root.child(emptyState(t, this.where().viewFile ?? "", this.error));
    const arr = this.arr();
    this.sel = resolveSel(this.sel, arr);
    const entry = entryOf(view, this.sel);
    const globals = globalActions(view, this);
    const notes = view.notes ?? [];
    return root
      .child(header(this, t, now))
      .when(Boolean(view.header.paused), (el) => el.child(paused(t)))
      .child(h_flex().flex_1().min_h_0().gap(10).items_stretch()
        .children(arr.columns.map((col) => column(this, t, col, now))))
      .when(notes.length > 0, (el) => el.child(notesRow(t, notes)))
      .child(h_flex().h(220).flex_none().gap(10).items_stretch()
        .child(pickPanel(this, t, arr, view.header.pick))
        .child(activityPanel(t, view, now)))
      .child(statusLine(this, t, now))
      .child(actionBar(this, t, entry, globals, isStale(view, now)));
  }
}
