// The dashboard's pieces: header, board cards and columns, the Pick next tree,
// activity and the action bar. Each reads the view and the theme and calls back
// into the view (main.js) for clicks; the state and the keys live there.

import { div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import {
  AGENT_GLYPH, CI_GLYPH, ago, liveAge, elapsed, pickSummary, FLASH_MS, isRepoKey, isStale, engineLabel,
  githubText, staleMark,
  cardBadge, slotsLabel, holdLabel, capView, closedView, noteBelowCap, rebasePill, reviewView, pickMark,
  epicView, epicGrant,
} from "./model.js";

// Column id -> the theme colour its title, count and card edge take.
export const COLUMN_TONE = { running: "working", needs: "blocked", hold: "accent", done: "done" };
const ACTIVITY_TONE = { report: "accent", spawn: "working", cleanup: "done", capped: "blocked" };
// The key each global action answers to, for its button's hint.
const GLOBAL_HINT = { refresh: "r", pause: "P", resume: "P", investigate: "i", prompter: "a", toggle_done: "D", fold_all: "C" };

// A small tag in a status colour, lightly tinted behind its text.
export function pill(t, text, color, tint = "26") {
  return h_flex().flex_none().h(18).px(6).items_center().rounded(5)
    .bg(color + tint).text_size(10.5).font_semibold().text_color(color).child(text);
}

// A pill that gives way on a narrow card: its text truncates rather than pushing the row's age off.
function shrinkingPill(t, text, color) {
  return h_flex().flex_shrink_1().min_w_0().h(18).px(6).items_center().rounded(5)
    .bg(color + "26").text_size(10.5).font_semibold().text_color(color)
    .child(div().min_w_0().truncate().child(text));
}

// A key hint as a little keycap.
function keycap(t, key) {
  return div().flex_none().h(17).px(5).rounded(5).border_1().border_color(t.border)
    .bg(t.background).text_size(10.5).text_color(t.muted).child(key);
}

export function button(t, id, label, { key, tone, active = false, dim = false, on }) {
  return h_flex().id(id).flex_none().h(28).px(9).gap(7).items_center().rounded(8).border_1()
    .border_color(active ? t.accent : t.border).bg(active ? t.raised : t.surface)
    .text_size(12).text_color(tone ? t[tone] : t.foreground).cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .when(dim, (el) => el.opacity(0.45))
    .on_click((ev, cx) => on(ev, cx))
    .child(label)
    .when(Boolean(key), (el) => el.child(keycap(t, key)));
}

const hhmm = (epoch) => {
  const d = new Date(epoch * 1000);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};
const clockText = (now) => {
  const d = new Date(now);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
};
const ref = (key) => {
  const i = key.search(/[#!?]/);
  return i < 0 ? key : key.slice(i);
};
const shortKey = (key) => (key.includes("/") ? key.split("/", 2)[1] : key);

function github(t, gh, elapsedSecs) {
  if (gh.state === "refreshing") {
    return h_flex().gap(6).items_center().text_color(t.accent)
      .child(div().w(10).frames(["◐", "◓", "◑", "◒"], 120).child("◐"))
      .child("GitHub refreshing");
  }
  // A refusal outranks the snapshot's age: the header must not say ok while GitHub refuses reads.
  const tone = gh.refused ? "blocked" : { ok: "done", stale: "working", old: "blocked" }[gh.state] ?? "working";
  const { head, rest } = githubText(gh, elapsedSecs);
  return h_flex().flex_shrink_1().min_w_0().gap(6).items_center()
    .child(div().flex_none().size(6).rounded_full().bg(t[tone]))
    .child(div().flex_none().whitespace_nowrap().text_color(t[tone]).child(head))
    .when(Boolean(rest), (el) => el.child(div().min_w_0().truncate().text_color(t[tone]).child(rest)))
    .when(Boolean(gh.error), (el) => el.child(div().min_w_0().truncate().text_color(t.blocked).child(`(${gh.error})`)));
}

function windDown(t, wd) {
  return wd.state === "yes"
    ? pill(t, `🌇 past ${wd.at}, kitchen closed`, t.blocked)
    : pill(t, `🌇 wind-down at ${wd.at}`, t.muted);
}

export function header(v, t, now) {
  const { view } = v;
  const h = view.header;
  const elapsedSecs = elapsed(view, now);
  const lastTick = liveAge(h.last_tick_s, view, now);
  const stale = isStale(view, now);
  // A dead view says nothing about the engine, so its label would only count up from a stale write.
  const engine = stale ? null : engineLabel(h.engine, view, now);
  const slots = slotsLabel(h);
  const on = v.machine() ?? null;
  return v_flex().gap(6)
    .child(h_flex().items_center().gap(12)
      .child(h_flex().h(28).px(12).items_center().rounded(9).bg(t.solid)
        .text_color(t.solid_foreground).font_semibold().child("🐙 Octopilot"))
      .when(Boolean(on), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(`· on ${on}`)))
      .child(div().text_size(12.5).font_semibold().text_color(h.needs ? t.blocked : t.dim)
        .child(`🔴 ${h.needs} needs you`))
      .child(div().text_size(12.5).text_color(t.working).child(`🟡 ${h.running} running`))
      .when(h.hold != null, (el) => el.child(div().text_size(12.5).text_color(t.muted).child(`💤 ${h.hold} on hold`)))
      .child(div().text_size(12.5).text_color(t.muted).child(`⚪ ${h.pick} to pick`))
      .when(slots != null, (el) => el.child(div().text_size(12.5).text_color(t.muted).child(slots)))
      .child(div().flex_1())
      .when(Boolean(h.wind_down) && h.wind_down.state !== "off", (el) => el.child(windDown(t, h.wind_down)))
      .child(div().text_size(12).text_color(t.dim).child(clockText(now))))
    .child(h_flex().items_center().gap(14).text_size(11.5).text_color(t.dim)
      .when(stale, (el) => el.child(div().font_semibold().text_color(t.blocked)
        .child(`headless dashboard not running (view ${Math.floor(elapsedSecs)} s old)`)))
      .child(github(t, h.github ?? {}, elapsedSecs))
      .child(`last tick ${lastTick == null ? "never" : `${ago(lastTick)} ago`}`)
      .when(Boolean(engine), (el) => el.child(div().text_color(t[engine.tone]).child(engine.text))));
}

export function paused(t) {
  return h_flex().h(30).px(14).items_center().rounded(9).bg(t.working + "26")
    .text_color(t.working).font_semibold().text_size(12)
    .child("⏸  PAUSED: no new sessions start until resumed (P); everything else runs");
}

// A stack's drafted layers, one line each; a layer whose PR moved since the draft is marked.
function reviewLayers(t, rv) {
  return v_flex().min_w_0().gap(1).text_size(11).text_color(t.muted)
    .children(rv.layers.map((l) => h_flex().min_w_0().gap(6).items_center().overflow_hidden()
      .child(div().w(42).flex_none().text_color(t.foreground).child(l.pr))
      .child(div().flex_none().text_color(t[l.tone]).child(l.verdict))
      .when(Boolean(l.comments), (el) => el.child(div().flex_none().child(`· ${l.comments}`)))
      .when(l.moved, (el) => el.child(div().flex_none().font_semibold().text_color(t.working).child("· moved")))))
    .when(Boolean(rv.more), (el) => el.child(div().text_color(t.muted).child(rv.more)));
}

// An epic card's status text, in its tone when it has one (a plan waiting, a finished epic).
function epicStatus(t, status) {
  const el = div().flex_none();
  return status.tone ? el.font_semibold().text_color(t[status.tone]).child(status.text) : el.child(status.text);
}

function epicBar(t, bar) {
  return h_flex().gap(2).h(4)
    .children(bar.map((s) => div().h(4).rounded(2).flex_basis(0).flex_grow(s.n).bg(t[s.tone])));
}

// The first part keeps its width; the others shrink, so a narrow card cuts the end with an ellipsis.
function rollupPart(t, p, first) {
  const el = div().min_w_0().truncate().flex_shrink(first ? 0 : 1);
  if (p.tone === "blocked") return el.font_semibold().text_color(t.blocked).child(p.text);
  if (p.tone === "foreground") return el.font_semibold().text_color(t.foreground).child(p.text);
  return el.child(p.text);
}

// The overall state: head and progress keep their width; the next step is cut at the end, in the
// working tone while it waits on the user.
function epicStage(t, stage) {
  const sep = () => div().flex_none().whitespace_nowrap().text_color(t.muted).child(" · ");
  return h_flex().min_w_0().text_size(11)
    .children([
      div().flex_none().font_semibold().text_color(t.foreground).child(stage.head),
      ...(stage.progress ? [sep(), div().flex_none().text_color(t.foreground).child(stage.progress)] : []),
      ...(stage.next ? [sep(), div().min_w_0().truncate().text_color(stage.you ? t.working : t.muted)
        .when(stage.you, (el) => el.font_semibold()).child(stage.next)] : []),
    ]);
}

function epicRollup(t, parts) {
  return h_flex().min_w_0().text_size(11).text_color(t.muted)
    .children(parts.flatMap((p, i) => [
      ...(i ? [div().flex_none().whitespace_nowrap().child(" · ")] : []),
      rollupPart(t, p, i === 0),
    ]));
}

// The amber block while a plan waits: what it is and where to answer it. Its button opens the
// epic's own chat, where the plan is read; nothing is approved from the card.
function epicPlan(v, t, e, banner, plan, prompter) {
  const control = plan ? button(t, `plan-${e.key}`, "read the plan", {
    key: "p", active: true,
    on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(plan, e, cx); },
  }) : prompter ? button(t, `prompter-${e.key}`, "prompter", {
    key: "a", active: true,
    on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(prompter, null, cx); },
  }) : null;
  const go = control?.on_mouse_down("left", (_ev, cx) => cx.stop_propagation()) ?? null;
  return v_flex().gap(4).px(9).py(8).rounded(8).bg(t.working + "26").text_size(11).text_color(t.foreground)
    .child(h_flex().gap(6).items_center()
      .child(div().text_size(12).font_semibold().text_color(t.working).child("◇"))
      .child(div().text_size(12).font_semibold().child(banner.head)))
    .child(div().child(banner.body))
    .child(div().child(banner.how))
    .when(Boolean(go), (el) => el.child(go));
}

// One session line: mark, repo and ref (the repo only when it is not the epic's), title, CI, word.
function epicLine(v, t, e, line) {
  const labelColor = line.quiet ? t.muted : t.foreground;
  const name = h_flex().min_w_0().flex_shrink(line.keyed ? 1 : 100)
    .when(Boolean(line.rp), (el) => el.child(div().min_w_0().truncate().flex_shrink(1)
      .text_color(line.keyed ? labelColor : t.muted)
      .when(line.keyed, (x) => x.font_semibold())
      .when(line.struck, (x) => x.line_through())
      .child(line.rp)))
    .when(Boolean(line.rf), (el) => el.child(div().flex_none().font_semibold().text_color(labelColor)
      .when(line.struck, (x) => x.line_through())
      .child(line.rf)));
  const row = h_flex().h(20).gap(5).items_center().min_w_0().text_size(11)
    .child(div().w(14).flex_none().text_center().text_color(t[line.tone]).child(line.mark))
    .when(Boolean(line.rp || line.rf), (el) => el.child(name))
    .child(div().min_w_0().truncate().flex_grow(1).flex_shrink(line.keyed ? 100 : 1)
      .text_color(line.quiet || (line.keyed && !line.problem) ? t.muted : t.foreground).child(line.title))
    .when(Boolean(line.ci), (el) => el.child(div().flex_none().text_size(10.5).text_color(t[line.ci[1]]).child(line.ci[0])))
    .when(Boolean(line.word), (el) => el.child(div().flex_none()
      .text_color(line.problem ? t.foreground : line.quiet ? t.muted : t[line.tone])
      .when(line.problem, (x) => x.font_semibold())
      .child(line.word)))
    // A double click focuses the session; a single click falls through and selects the card.
    .when(line.click, (el) => el.id(`epic-${e.key}-${line.child.id}`).cursor_pointer().hover((s) => s.bg(t.hover))
      .on_click((ev, cx) => {
        if (ev.click_count < 2) return;
        cx.stop_propagation();
        v.focusChild(e, line.child, cx);
      }));
  if (!line.problem) return row;
  // The why has a line of its own above the note; either one alone wraps onto both.
  const both = Boolean(line.lead && line.detail);
  const text = (bold, value) => div().min_w_0().when(both, (el) => el.truncate())
    .when(bold, (el) => el.font_semibold()).child(value);
  return v_flex().rounded(5).bg(t.blocked + "26").px(4).pb(3).child(row)
    .child(v_flex().pl(19).max_h(30).min_w_0().overflow_hidden().text_size(11).line_height("15px").text_color(t.foreground)
      .when(Boolean(line.lead), (el) => el.child(text(true, line.lead)))
      .when(Boolean(line.detail), (el) => el.child(text(false, line.detail))));
}

function epicMore(v, t, e, ev) {
  return h_flex().id(`epic-more-${e.key}`).h(20).gap(5).items_center().text_size(11).text_color(t.muted)
    .cursor_pointer().hover((s) => s.bg(t.hover))
    .on_click((_ev, cx) => { cx.stop_propagation(); v.toggleEpic(e.key, cx); })
    .child(div().flex_none().child(ev.opened ? "▾" : "▸"))
    .child(div().min_w_0().truncate().child(ev.more));
}

// The epic's parts under the status row; the card calls it only with an epic view.
function epicBody(v, t, e, ev) {
  const prompter = (v.view.global_actions ?? []).find((a) => a.id === "prompter");
  const ack = ev.finished ? e.actions?.find((a) => a.id === "ack") : undefined;
  return v_flex().min_w_0().gap(5)
    .when(Boolean(ev.banner), (el) => el.child(epicPlan(v, t, e, ev.banner, ev.plan, prompter)))
    .when(ev.empty, (el) => el.child(div().text_size(11).text_color(t.muted).child("No sessions proposed yet.")))
    .when(Boolean(ev.stage), (el) => el.child(epicStage(t, ev.stage)))
    .when(Boolean(ev.bar), (el) => el.child(epicBar(t, ev.bar)))
    .when(Boolean(ev.rollup), (el) => el.child(epicRollup(t, ev.rollup)))
    .when(ev.lines.length > 0, (el) => el.child(v_flex().min_w_0().gap(1)
      .children(ev.lines.map((line) => epicLine(v, t, e, line)))))
    .when(Boolean(ev.more), (el) => el.child(epicMore(v, t, e, ev)))
    .when(ev.finished, (el) => el.child(div().text_size(11).text_color(t.muted).child("Closing the issue is your call.")))
    .when(Boolean(ack), (el) => el.child(button(t, `ack-${e.key}`, "ack", {
      key: "x",
      on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(ack, e, cx); },
    }).on_mouse_down("left", (_ev, cx) => cx.stop_propagation())));
}

// The selected card's edge is its own left border drawn thicker, so it follows the rounded
// corners; the padding gives back what the border takes, so the text never moves.
function card(v, t, e, tone, now) {
  const sel = v.sel === e.key;
  const { view } = v;
  const quiet = liveAge(e.quiet_s, view, now);
  const stalled = Boolean(e.stalled) || e.kind === "STALLED";
  const agent = e.agent ? AGENT_GLYPH[e.agent] ?? ["?", "dim"] : null;
  const ev = epicView(e, v.epicOpen.has(e.key));
  const ci = ev ? null : CI_GLYPH[e.checks];
  const mark = staleMark(e, view, now);
  const badge = cardBadge(e);
  const hold = holdLabel(e.hold);
  const cap = capView(e);
  const closed = closedView(e);
  const rb = rebasePill(e);
  // A plan waiting says the same as the note, so the note steps aside for it.
  const note = ev?.waiting ? null : noteBelowCap(e);
  const rv = reviewView(e);
  // The read button opens the draft's reader, the one place to publish from; a press must not select the card.
  const review = rv?.button && rv.action ? button(t, `review-${e.key}`, rv.button, {
    key: "p", active: true, dim: isStale(view, now),
    on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(rv.action, e, cx); },
  }).on_mouse_down("left", (_ev, cx) => cx.stop_propagation()) : null;
  const autoStarted = e.auto?.state === "started" && !rv;
  // The reset is a button of its own: a press on it must not select or open the card.
  // An epic card resets its capped sessions with the same button (grant), since its own cap is null.
  const resetAction = cap?.action ?? epicGrant(e);
  const reset = resetAction ? button(t, `cap-${e.key}`, "reset rounds", {
    key: "R", tone: "blocked",
    on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(resetAction, e, cx); },
  }).on_mouse_down("left", (_ev, cx) => cx.stop_propagation()) : null;
  // The remove is a button of its own, as the reset is.
  const remove = closed?.action ? button(t, `closed-${e.key}`, "remove", {
    key: "del", tone: "blocked",
    on: (_ev, cx) => { cx.stop_propagation(); v.sel = e.key; v.press(closed.action, e, cx); },
  }).on_mouse_down("left", (_ev, cx) => cx.stop_propagation()) : null;
  return v_flex().id(`card-${e.key}`).relative().overflow_hidden().flex_none()
    .rounded(12).border_1().border_color(sel ? t[tone] : t.border)
    .when(sel, (el) => el.border_l(3)).bg(sel ? t.raised : t.background).pl(sel ? 12 : 14).pr(12).py(9).gap(5).cursor_pointer()
    .hover((s) => s.border_color(sel ? t[tone] : t.input))
    .on_click((ev, cx) => v.pickEntry(e.key, ev.click_count, cx))
    .child(h_flex().items_center().gap(6).min_w_0()
      .child(div().font_semibold().text_size(12.5).text_color(t.foreground).truncate()
        .when(Boolean(closed?.struck), (el) => el.line_through().text_color(t.muted)).child(e.label))
      .when(Boolean(e.draft), (el) => el.child(pill(t, "draft", t.muted)))
      .when(Boolean(rb), (el) => el.child(pill(t, rb.text, t[rb.tone])))
      .when(Boolean(ev), (el) => el.child(pill(t, ev.pill.text, t[ev.pill.tone], ev.pill.tint)))
      .when(Boolean(rv), (el) => el.child(pill(t, rv.pill.text, t[rv.pill.tone])))
      .when(autoStarted, (el) => el.child(pill(t, "auto", t.muted)))
      .when(Boolean(closed), (el) => el.child(pill(t, closed.text, t.blocked, "40")))
      .when(Boolean(cap), (el) => el.child(pill(t, "⛔ round limit", t.blocked, "40")))
      .child(div().flex_1())
      .when(Boolean(ci), (el) => el.child(div().text_size(12).text_color(t[ci[1]]).child(ci[0])))
      .when(Boolean(mark), (el) => el.child(div().flex_none().text_size(11).text_color(t.working).child(mark))))
    .child(div().h(34).overflow_hidden().text_size(12).line_height("17px")
      .text_color(closed ? t.muted : t.foreground).child(e.title || "untitled"))
    .child(h_flex().items_center().gap(6).min_w_0().text_size(11).text_color(t.muted)
      .when(Boolean(agent), (el) => el.child(div().text_color(t[agent[1]]).child(agent[0])))
      .child(closed ? div().font_semibold().text_color(t.blocked).min_w_0().truncate().child(closed.reason)
        : cap ? div().font_semibold().text_color(t.blocked).child(cap.label)
          : rv ? div().flex_none().font_semibold().text_color(t[rv.statusTone]).child(rv.label)
            : ev ? epicStatus(t, ev.status)
              : e.kind.toLowerCase())
      .when(Boolean(rv?.comments) && rv.state === "ready", (el) => el.child(div().min_w_0().truncate().child(`· ${rv.comments}`)))
      .when(e.rounds != null && !cap && !closed && !rv && !ev, (el) => el.child(`${e.rounds}/${e.max_rounds}`))
      .when(Boolean(badge), (el) => el.child(shrinkingPill(t, badge, t.working)))
      .child(div().flex_1())
      .child(div().text_color(stalled ? t.blocked : t.dim).child(ago(quiet))))
    .when(Boolean(ev), (el) => el.child(epicBody(v, t, e, ev)))
    .when(Boolean(rv?.layers.length), (el) => el.child(reviewLayers(t, rv)))
    .when(Boolean(cap), (el) => el.child(div().text_size(11).text_color(t.muted).child(cap.reason)))
    .when(Boolean(reset), (el) => el.child(reset))
    .when(Boolean(remove), (el) => el.child(remove))
    .when(Boolean(review), (el) => el.child(review))
    .when(Boolean(hold), (el) => el.child(div().text_size(11).text_color(t.accent).truncate().child(hold)))
    .when(Boolean(note), (el) => el.child(div().h(30).overflow_hidden().text_size(11)
      .line_height("15px").text_color(t.dim).child(note)));
}

export function column(v, t, col, now) {
  const tone = COLUMN_TONE[col.id] ?? "dim";
  const cards = col.shown.map((e) => card(v, t, e, tone, now));
  return v_flex().flex_1().min_w_0().min_h(0).overflow_hidden().rounded(14).border_1().border_color(t.border)
    .bg(t.surface).p(8).gap(8)
    .child(h_flex().items_center().gap(7).px(4).pt(2)
      .child(div().text_size(12.5).font_semibold().text_color(t[tone]).truncate().child(col.title))
      .child(pill(t, String(col.shown.length), t[tone]))
      .child(div().flex_1()))
    .child(div().flex_1().min_h(0).relative()
      .child(v_flex().id(`col-${col.id}`).absolute().inset_0().overflow_y_scroll()
        .track_scroll(v.scrolls[col.id]).gap(8)
        .children(cards.length ? cards : [div().py(24).text_center().text_color(t.dim)
          .child("—")])));
}

function repoRow(v, t, line) {
  const sel = v.sel === line.key;
  const name = line.slug.split("/").pop();
  return h_flex().id(`repo-${line.slug}`).h(30).px(10).gap(8).items_center().rounded(8)
    .when(sel, (el) => el.bg(t.raised).border_1().border_color(t.border))
    .cursor_pointer().hover((s) => s.bg(t.hover))
    .on_click((ev, cx) => v.pickEntry(line.key, ev.click_count, cx))
    .child(div().w(12).text_color(t.muted).child(line.open ? "▾" : "▸"))
    .child(div().font_semibold().text_size(12.5).text_color(t.foreground).child(name))
    .child(pill(t, String(line.entries.length), t.muted))
    .child(div().flex_1().min_w_0().truncate().text_size(11).text_color(t.dim)
      .child(line.open ? "" : pickSummary(line.entries)));
}

function pickRow(v, t, line) {
  const e = line.entry;
  const sel = v.sel === e.key;
  const mark = pickMark(e);
  return h_flex().id(`pick-${e.key}`).h(28).pl(22).pr(10).gap(8).items_center().rounded(8)
    .when(sel, (el) => el.bg(t.raised).border_1().border_color(t.border))
    .cursor_pointer().hover((s) => s.bg(t.hover))
    .on_click((ev, cx) => v.pickEntry(e.key, ev.click_count, cx))
    .child(div().w(18).text_color(t.dim).child(line.last ? "└─" : "├─"))
    .child(div().w(30).text_size(11).text_color(t.dim).child(`${e.index}`))
    .child(div().w(72).flex_none().font_semibold().text_size(12).text_color(t.foreground).truncate()
      .child(ref(e.key)))
    .child(div().flex_1().min_w_0().truncate().text_size(12).text_color(t.muted).child(e.title || ""))
    .when(Boolean(mark), (el) => el.child(pill(t, mark.text, t[mark.tone])))
    .child(pill(t, e.pick_kind, t.muted));
}

export function pickPanel(v, t, arr, total) {
  return v_flex().flex_basis(0).flex_grow(4).min_w_0().min_h(0).overflow_hidden().rounded(14).border_1().border_color(t.border)
    .bg(t.surface).p(8).gap(6)
    .child(h_flex().items_center().gap(7).px(4).pt(2)
      .child(div().text_size(12.5).font_semibold().child("⚪ Pick next"))
      .child(pill(t, String(total), t.muted))
      .child(div().flex_1())
      .child(div().text_size(10.5).text_color(t.dim).child("# is what go N takes")))
    .child(div().flex_1().min_h(0).relative()
      .child(v_flex().id("pick").absolute().inset_0().overflow_y_scroll()
        .track_scroll(v.scrolls.pick).gap(1)
        .children(arr.tree.length
          ? arr.tree.map((line) => (line.kind === "repo" ? repoRow(v, t, line) : pickRow(v, t, line)))
          : [div().py(20).text_center().text_size(12).text_color(t.dim).child("nothing to pick")])));
}

export function activityPanel(t, view, now) {
  const rows = view.activity ?? [];
  return v_flex().flex_basis(0).flex_grow(1).min_w_0().min_h(0).overflow_hidden().rounded(14).border_1().border_color(t.border)
    .bg(t.surface).p(10).gap(4)
    .child(div().px(4).pt(2).pb(4).text_size(12.5).font_semibold().child("Activity"))
    .children(rows.length
      ? rows.map((a) => h_flex().h(22).px(4).gap(8).items_center()
        .child(div().w(38).flex_none().text_size(11).text_color(t.dim).child(hhmm(a.at)))
        .child(div().w(62).flex_none().text_size(11).font_semibold()
          .text_color(t[ACTIVITY_TONE[a.kind]] ?? t.muted).child(a.kind))
        .child(div().w(104).flex_none().truncate().text_size(11).text_color(t.muted).child(shortKey(a.key)))
        .child(div().flex_1().min_w_0().truncate().text_size(11).text_color(t.dim).child(a.detail)))
      : [div().px(4).text_size(11.5).text_color(t.dim).child("no events yet")]);
}

export function notesRow(t, notes) {
  return h_flex().flex_wrap().gap(6).items_center().min_h(20)
    .child(div().text_size(11).text_color(t.dim).child("notes"))
    .children((notes ?? []).map((n) => pill(t, `${n.kind.toLowerCase()} ${shortKey(n.key)}`, t.working)));
}

// The confirm bar while a press is armed, else the last flash, else an empty
// line of the same height so nothing jumps.
export function statusLine(v, t, now) {
  const p = v.pending;
  if (p && now < p.until) {
    return h_flex().h(32).px(12).items_center().rounded(9).bg(t.working).text_color(t.background)
      .font_semibold().text_size(12.5).truncate()
      .child(p.text);
  }
  if (v.error) {
    return h_flex().h(32).px(12).items_center().rounded(9).bg(t.raised)
      .text_size(12.5).text_color(t.blocked).truncate().child(v.error);
  }
  const f = v.flash;
  if (f && now - f.at < FLASH_MS) {
    return h_flex().h(32).px(12).gap(8).items_center().rounded(9).bg(t.raised)
      .text_size(12.5).text_color(f.ok ? t.foreground : t.blocked).truncate()
      .child(div().size(6).rounded_full().bg(f.ok ? t.done : t.blocked))
      .child(f.text);
  }
  return div().h(32);
}

// The selected row's actions on the first row, the board's and the mod's own on the second,
// so neither overlaps the other on a narrow window. With the engine stale the row actions are
// greyed: they still send, but may not apply.
export function actionBar(v, t, entry, globals, stale) {
  const rowButtons = entry
    ? entry.actions.map((a) => button(t, `act-${a.id}`, a.label, {
      key: a.key, tone: a.id === "remove" ? "blocked" : undefined, dim: stale,
      on: (_ev, cx) => v.press(a, entry, cx),
    }))
    : [];
  const hint = isRepoKey(v.sel) ? "enter folds this repo · h/l opens it" : "select a card or a row";
  return v_flex().flex_none().px(8).py(7).gap(6).rounded(12).border_1().border_color(t.border).bg(t.surface)
    .child(h_flex().h(32).min_w_0().gap(6).items_center().overflow_hidden()
      .children(rowButtons.length ? rowButtons : [div().px(4).text_size(11.5).text_color(t.dim).child(hint)]))
    .child(h_flex().h(32).min_w_0().gap(6).items_center().overflow_hidden()
      .children(globals.map((g) => button(t, `g-${g.id}`, g.label, {
        key: GLOBAL_HINT[g.id], active: g.active, tone: g.tone, on: (_ev, cx) => v.press(g, null, cx),
      }))));
}

// The buttons the board's keys also reach, for the bar's right side.
export function globalActions(view, v) {
  const list = (view.global_actions ?? []).filter((a) => a.id !== "toggle_done");
  const shown = list.map((a) => ({ ...a, tone: a.id === "pause" || a.id === "resume" ? "working" : undefined }));
  return [
    ...shown,
    { id: "fold_all", label: v.anyCollapsed(view) ? "open all" : "fold all" },
    { id: "toggle_done", label: v.doneLabel(view), active: v.showDone },
  ];
}

export function emptyState(t, path, error) {
  return v_flex().size_full().items_center().justify_center().gap(8).p(24)
    .child(div().text_size(15).font_semibold().child("🐙 Waiting for octopilot"))
    .child(div().text_size(12).text_color(t.muted).text_center()
      .child("No view.json yet. The headless engine writes it: start dashboard.sh --headless in the Octopilot tab."))
    .child(div().text_size(11).text_color(t.dim).child(path))
    .when(Boolean(error), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(error)));
}

