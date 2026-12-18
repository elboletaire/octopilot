// The dialogs the mod opens over itself: the held-start alert (past
// wind-down or at the cap), the investigate form and the draft reader. They draw
// from the view's state (main.js owns it and the actions they send).

import { div } from "gpui-kit";
import { v_flex, h_flex, Input, TextView } from "gpui-base";
import { button, pill } from "./parts.js";
import { ago, reviewView } from "./model.js";

export function kitchenDialog(v, t, p) {
  return v_flex().id("kitchen").track_focus(v.handle).on_key_down((e, cx) => v.dialogKey(e, cx))
    .size_full().p(20).gap(12).rounded(14).bg(t.popover).border_1().border_color(t.blocked)
    .child(h_flex().items_center().gap(10)
      .child(div().text_size(16).font_semibold().text_color(t.blocked).child("🍳 Start held"))
      .child(div().flex_1())
      .child(div().text_size(11).text_color(t.dim).child(`cancels in ${v.left}s`)))
    .child(div().text_size(12.5).text_color(t.foreground).child(p.message || "The kitchen is closed."))
    .when(Boolean(p.key), (el) => el.child(div().px(12).py(9).rounded(10).bg(t.surface)
      .font_semibold().text_size(13).child(p.key)))
    .child(div().text_size(12).text_color(t.muted).child("Start it anyway, or leave it."))
    .child(div().flex_1())
    .child(h_flex().justify_end().gap(8)
      .child(button(t, "kitchen-cancel", "Cancel", { key: "n", on: (_e, cx) => v.dialogClose(cx) }))
      .child(button(t, "kitchen-start", "Start anyway", {
        key: "g", active: true, tone: "working", on: (_e, cx) => v.kitchenStart(cx),
      })));
}

function field(t, label, state) {
  return v_flex().gap(6)
    .child(div().text_size(11.5).text_color(t.dim).child(label))
    .child(Input.new(state).h(36).px(10).rounded(9).border_1().border_color(t.input)
      .bg(t.background).text_size(12.8).text_color(t.foreground));
}

export function investigateDialog(v, t) {
  return v_flex().id("investigate").track_focus(v.handle).on_key_down((e, cx) => v.dialogKey(e, cx))
    .size_full().p(20).gap(12).rounded(14).bg(t.popover).border_1().border_color(t.border)
    .child(h_flex().items_center().gap(10)
      .child(div().flex_1().text_size(16).font_semibold().child("🔎 Investigate"))
      .child(div().text_size(11).text_color(t.dim).child("Esc to close")))
    .child(field(t, "Repo (owner/repo or name)", v.repo))
    .child(field(t, "Question", v.question))
    .child(h_flex().id("investigate-ro").items_center().gap(9).cursor_pointer()
      .on_click((_e, cx) => { v.readOnly = !v.readOnly; cx.notify(); })
      .child(div().size(16).rounded(4).border_1().border_color(v.readOnly ? t.accent : t.input)
        .bg(v.readOnly ? t.accent : t.background).text_size(11).text_color(t.accent_foreground)
        .flex().items_center().justify_center()
        .child(v.readOnly ? "✓" : ""))
      .child(div().text_size(12.5).text_color(t.muted).child("Read-only: a report, no commits or PR")))
    .when(Boolean(v.error), (el) => el.child(div().text_size(12).text_color(t.blocked).child(v.error)))
    .child(div().flex_1())
    .child(h_flex().justify_end().gap(8)
      .child(button(t, "inv-cancel", "Cancel", { key: "esc", on: (_e, cx) => v.dialogClose(cx) }))
      .child(button(t, "inv-send", "Investigate", {
        active: true, tone: "accent", on: (_e, cx) => v.investigateSubmit(cx),
      })));
}

// "#2032", "#2032 and #2033", "#2031, #2032 and #2033".
const joinPrs = (prs) => (prs.length < 2 ? prs.join("") : `${prs.slice(0, -1).join(", ")} and ${prs.at(-1)}`);

// The draft reader: the markdown of `dashboard.sh --action draft`, and the publish confirm. The
// primary button is the publish; a stale draft's button asks the agent to update it first.
export function draftDialog(v, t, p) {
  const review = p.review ?? {};
  const rv = reviewView({ review });
  const layers = review.layers ?? [];
  const stacked = layers.length > 1;
  const moved = layers.filter((l) => l.stale).map((l) => `#${l.pr}`);
  const publishing = rv?.state === "publishing";
  const stale = rv?.state === "stale";
  const primary = v.draftPublishable()
    ? (stale ? { label: "Update the draft", tone: "working" } : { label: "Publish as your review", tone: "accent" })
    : null;
  const webUrl = /^https?:\/\//.test(p.url ?? "");
  const sub = [p.title, `drafted ${ago(Date.now() / 1000 - review.at)} ago`].filter(Boolean).join(" · ");
  const hint = publishing
    ? h_flex().gap(4).child(div().font_semibold().text_color(t.accent).child("Publishing:"))
      .child("the agent is posting this review now.")
    : `Something to change? Tell the prompter: tell ${p.label} -- <what to change>. To discard the draft, `
      + "close this and press del on the card.";
  const text = v.draftText != null
    ? TextView.markdown("draft", v.draftText).raw_html(false).selectable(true).text_size(12.8)
    : div().size_full().flex().items_center().justify_center()
      .text_color(v.draftError ? t.blocked : t.muted).child(v.draftError ?? "reading the draft…");
  return v_flex().id("draft").track_focus(v.handle).on_key_down((e, cx) => v.dialogKey(e, cx))
    .size_full().p(20).gap(12).rounded(14).bg(t.popover).border_1().border_color(t.border)
    .child(h_flex().items_center().gap(10)
      .child(div().text_size(16).font_semibold().child("📝 Review draft"))
      .child(div().text_size(12.5).font_semibold().child(p.label))
      .when(Boolean(rv), (el) => el.child(pill(t, rv.pill.text, t[rv.pill.tone])))
      .child(div().flex_1())
      .child(div().text_size(11).text_color(t.dim).child("Esc to close")))
    .child(div().text_size(11.5).text_color(t.muted).truncate().child(sub))
    .when(stale, (el) => el.child(v_flex().flex_none().gap(3).px(12).py(9).rounded(10)
      .bg(t.working + "26").text_size(12).text_color(t.working)
      .child(div().font_semibold().child(stacked
        ? `${joinPrs(moved)} ${moved.length === 1 ? "has" : "have"} new commits since this draft.`
        : "The PR has new commits since this draft."))
      .child("Nothing is posted now: the agent reviews the new commits, updates the draft, and the card "
        + "comes back to Needs you for you to publish.")))
    .child(v_flex().id("draft-text").flex_1().min_h(0).overflow_y_scroll().p(14).rounded(10).border_1()
      .border_color(t.border).bg(t.background).child(text))
    .child(h_flex().items_center().gap(8)
      .child(div().flex_1().min_w_0().text_size(11.5).text_color(t.muted).child(hint))
      .child(button(t, "draft-close", "Close", { key: "esc", on: (_e, cx) => v.dialogClose(cx) }))
      .when(webUrl, (el) => el.child(button(t, "draft-pr", "Open PR", { key: "o", on: (_e, cx) => v.openPr(cx) })))
      .when(Boolean(primary), (el) => el.child(button(t, "draft-publish", primary.label, {
        key: "y", active: true, tone: primary.tone, on: (_e, cx) => v.draftPublish(cx),
      }))));
}
