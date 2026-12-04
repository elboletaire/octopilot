// Whether the chat transcript follows its end, as pure rules over the scroll position, so they can be
// tested without the view. main.js reads the position from its scroll handle.

// Whether a scroll position is at its end, within `slack` px.
export function atEnd({ y, viewport, content }, slack) {
  return y + viewport >= content - slack;
}

// The follow state once a gesture on the transcript ends: at the end it follows; moved toward the start
// it stops; otherwise (no movement, or a move down short of the end) it keeps what it was.
export function settle({ following, fromY, y, end }) {
  if (end) return true;
  if (fromY != null && y < fromY - 0.5) return false;
  return following;
}
