// Reads Octopilot's state.json and events.jsonl (see ../scan.py) into
// what the kitchen draws: one takoyaki per tracked item, and a reaction
// plus a log line per event.

import type { LogLine } from '../types'
import type { Ball, BallState, Mood } from './scene'

export type OctopilotEvent = {
  at: number
  kind: string
  key?: string
  [field: string]: unknown
}

export type Reaction = {
  mood: Mood
  ms: number
  burst?: 'steam' | 'smoke' | 'sparkle' | 'heart' | 'ink' | 'batter' | 'zzz' | 'bang'
  key?: string // the item the burst rises from
  line?: LogLine
}

// `balls` are on the pan, one per hole; `boxed` are done and out of it; `held`
// are on hold, out of the pan and holding no hole.
export type Kitchen = { balls: Ball[]; boxed: Ball[]; held: Ball[]; paused: boolean; holes: number }

const str = (v: unknown) => (typeof v === 'string' ? v : '')

// Scan rows (snapshot.json) of the Needs you column (dashboard.py NEEDS_ROWS):
// they wait for the user, so they burn in the pan.
const NEEDS_KINDS = new Set(['READY', 'PUBLISH', 'CAPPED', 'STALLED', 'BLOCKED', 'CLOSED'])
// The rows that place a takoyaki: DONE goes on the shelf and HOLD to the On hold list.
const STATE_KINDS = new Set([...NEEDS_KINDS, 'DONE', 'HOLD', 'PUSHED'])

function stateKinds(snapshotText: string): Map<string, string> {
  try {
    const rows = (JSON.parse(snapshotText) as { rows?: { kind?: string; key?: string }[] }).rows
    return new Map(
      (rows ?? []).filter(r => r.key && STATE_KINDS.has(r.kind ?? '')).map(r => [r.key!, r.kind!]),
    )
  } catch {
    return new Map()
  }
}

const isDone = (b: Ball) => b.state === 'done'

// The engine's state, from the headless dashboard's view.json header
// (../../herdr-app/CONTRACT.md). `at` is the view's generated_at, in ms.
export type EngineView = { acting: boolean; at: number }

// The headless dashboard rewrites the view at least every 5 s, so a view older
// than this is stale (no dashboard running).
export const ENGINE_STALE_MS = 15000

export function readEngine(viewText: string): EngineView | undefined {
  try {
    const view = JSON.parse(viewText) as { generated_at?: unknown; header?: { engine?: { state?: unknown } } }
    const state = view.header?.engine?.state
    if (typeof view.generated_at !== 'number' || typeof state !== 'string') return undefined
    return { acting: state === 'acting', at: view.generated_at * 1000 }
  } catch {
    return undefined
  }
}

// Whether the engine is acting, or undefined when its view is missing or stale.
export function engineActing(engine: EngineView | undefined, nowMs: number): boolean | undefined {
  if (!engine || nowMs - engine.at > ENGINE_STALE_MS) return undefined
  return engine.acting
}

export function readKitchen(
  stateText: string,
  nowSec: number,
  maxActive = 6,
  snapshotText = '',
): Kitchen {
  let state: Record<string, unknown>
  try {
    state = JSON.parse(stateText) as Record<string, unknown>
  } catch {
    return { balls: [], boxed: [], held: [], paused: false, holes: maxActive }
  }
  const kinds = stateKinds(snapshotText)
  const items = (state.items ?? {}) as Record<string, Record<string, unknown>>
  const all = Object.entries(items)
    .map(([key, item]) => ({ key, item, added: Number(item.added) || 0 }))
    .sort((a, b) => a.added - b.added)
    .map(({ key, item, added }) => ({
      key,
      state: ballState(item, kinds.get(key)),
      ageMin: added ? Math.max(0, (nowSec - added) / 60) : 0,
    }))
  const onHold = (b: Ball) => ['HOLD', 'PUSHED'].includes(kinds.get(b.key) ?? '')
  const waiting = all.filter(b => !isDone(b) && !onHold(b))
  // With more than the holes, the ones burning get them first.
  const kept = new Set([...waiting].sort((a, b) => +(b.state === 'burnt') - +(a.state === 'burnt')).slice(0, maxActive))

  return {
    balls: waiting.filter(b => kept.has(b)),
    boxed: all.filter(isDone),
    held: all.filter(onHold),
    paused: state.paused === true,
    holes: maxActive,
  }
}

// Its column on the board, never its last report, which can be older than the work.
function ballState(item: Record<string, unknown>, kind = ''): BallState {
  if (NEEDS_KINDS.has(kind)) return 'burnt'
  if (kind === 'DONE') return 'done'
  return item.session ? 'cooking' : 'raw'
}

// New events since the last read. `seen` holds the lines already taken at
// the newest second, so a rewrite of the file (the log is trimmed in place)
// neither replays nor drops anything.
export function newEvents(
  text: string,
  cursor: { at: number; seen: string[] },
): { events: OctopilotEvent[]; cursor: { at: number; seen: string[] } } {
  const events: OctopilotEvent[] = []
  let at = cursor.at
  let seen = cursor.seen
  for (const line of text.split('\n')) {
    if (!line.trim()) continue
    let ev: OctopilotEvent
    try {
      ev = JSON.parse(line) as OctopilotEvent
    } catch {
      continue
    }
    if (typeof ev.at !== 'number' || ev.at < cursor.at) continue
    if (ev.at === cursor.at && cursor.seen.includes(line)) continue
    events.push(ev)
    if (ev.at > at) {
      at = ev.at
      seen = [line]
    } else if (ev.at === at) {
      seen = [...seen, line]
    }
  }
  return { events, cursor: { at, seen } }
}

const short = (key?: string) => (key ? key.replace(/^[^/]+\//, '') : '')

// A report's first non-empty line, cut short: a log row is one line.
const firstLine = (text: string) => (text.split('\n').find(l => l.trim()) ?? '').trim().slice(0, 80)

const withReason = (words: string[], reason: string) =>
  `${words.filter(Boolean).join(' ')}${reason ? `: ${reason}` : ''}`

// A drafted review's verdict and comment count, as the draft event carries them.
const VERDICT_WORDS: Record<string, string> = { approve: 'approve', changes: 'request changes', mixed: 'mixed' }
const countComments = (n: unknown) => (typeof n === 'number' && n > 0 ? `${n} comment${n === 1 ? '' : 's'}` : '')

export function react(ev: OctopilotEvent): Reaction {
  const key = ev.key
  const k = short(key)
  const at = ev.at
  const line = (text: string, tone: LogLine['tone'] = 'info'): LogLine => ({ at, text, tone })

  switch (ev.kind) {
    case 'engine-error':
      return { mood: 'worried', ms: 3000, burst: 'smoke', key, line: line(str(ev.msg) || `engine-error ${k}`, 'bad') }
    case 'engine-skip':
      return {
        mood: 'worried',
        ms: 3000,
        burst: 'smoke',
        line: line(`skipped: ${str(ev.left) || str(ev.reason)}`, 'bad'),
      }
    case 'held':
      return {
        mood: 'worried',
        ms: 2500,
        burst: 'smoke',
        key,
        line: line(`held ${k || 'request'}: ${str(ev.reason)}`),
      }
    case 'go-refused':
    case 'request-refused': {
      const verb = str(ev.verb) || (ev.kind === 'go-refused' ? 'go' : 'request')
      const text = [verb, k, 'refused:', str(ev.reason)].filter(Boolean).join(' ')
      return { mood: 'sad', ms: 3500, burst: 'smoke', key, line: line(text, 'bad') }
    }
    case 'go':
      if (ev.auto) return { mood: 'flip', ms: 2000, key, line: line(`auto-started ${k} ${str(ev.title)}`.trim(), 'good') }
      return { mood: 'flip', ms: 2000, key, line: line(`started ${k} ${str(ev.title)}`.trim(), 'good') }
    case 'tick': {
      const active = typeof ev.active === 'number' ? ev.active : 0
      return { mood: 'flip', ms: 2500, burst: 'steam', line: line(`tick · ${active} cooking`) }
    }
    case 'spawn':
      return {
        mood: 'pour',
        ms: 2500,
        burst: 'batter',
        key,
        line: line(`new order ${k} ${str(ev.title)}`.trim(), 'good'),
      }
    case 'sent':
      return { mood: 'flip', ms: 1500, key, line: line(`→ ${k} ${str(ev.text)}`.trim()) }
    case 'report': {
      const state = str(ev.state)
      const msg = firstLine(str(ev.msg))
      const text = `${state} ${k}${msg ? `: ${msg}` : ''}`
      if (state === 'ready') return { mood: 'happy', ms: 4000, burst: 'sparkle', key, line: line(text, 'good') }
      if (state === 'capped') return { mood: 'happy', ms: 3000, burst: 'steam', key, line: line(text) }
      if (state === 'held') return { mood: 'flip', ms: 2000, burst: 'zzz', key, line: line(text) }
      if (state === 'stalled') return { mood: 'worried', ms: 3000, burst: 'smoke', key, line: line(text, 'bad') }
      return { mood: 'sad', ms: 4500, burst: 'smoke', key, line: line(text, 'bad') }
    }
    case 'request':
      if (ev.auto) {
        const target = short(str(ev.text).replace(/^go\s+/, ''))
        return { mood: 'flip', ms: 1500, line: line(`auto-review: go ${target}`.trim()) }
      }
      return { mood: 'surprised', ms: 2000, burst: 'bang', line: line(`asked: ${str(ev.text)}`) }
    case 'draft': {
      const verdict = VERDICT_WORDS[str(ev.verdict)] ?? str(ev.verdict)
      const comments = countComments(ev.comments)
      const text = `review ready ${k}: ${verdict}${comments ? `, ${comments}` : ''}`
      return { mood: 'happy', ms: 4000, burst: 'sparkle', key, line: line(text, 'good') }
    }
    case 'published': {
      const verdict = VERDICT_WORDS[str(ev.verdict)] ?? str(ev.verdict)
      return {
        mood: 'serve',
        ms: 3500,
        burst: 'heart',
        key,
        line: line(`review posted ${k}${verdict ? ` (${verdict})` : ''}`, 'good'),
      }
    }
    case 'draft-none':
      return {
        mood: 'flip',
        ms: 2000,
        key,
        line: line(withReason(['nothing to post', k], str(ev.reason))),
      }
    case 'cleanup':
    case 'merged':
      return { mood: 'serve', ms: 3500, burst: 'heart', key, line: line(`served ${k} (merged)`, 'good') }
    case 'pause':
      return { mood: 'flip', ms: 2000, line: line('paused: no new sessions') }
    case 'resume':
      return { mood: 'surprised', ms: 1500, line: line('resumed') }
    case 'round':
    case 'reviewed':
      return { mood: 'flip', ms: 2000, key, line: line(`review round ${k}`) }
    case 'capped': {
      const why = str(ev.why) === 'rerequest' ? ': re-review requested' : ''
      return { mood: 'worried', ms: 2500, key, line: line(`round limit ${k}${why}`, 'bad') }
    }
    case 'reset-rounds':
      return { mood: 'flip', ms: 2000, key, line: line(`rounds reset ${k}`, 'good') }
    case 'feedback':
      return { mood: 'flip', ms: 1500, key, line: line(`feedback ${k}`) }
    case 'heartbeat':
      return { mood: 'idle', ms: 0, burst: 'steam', key }
    case 'reboot':
      return { mood: 'surprised', ms: 2000, burst: 'bang', key, line: line(`reboot ${k}`, 'bad') }
    case 'decline':
    case 'untrack':
    case 'detach':
      return { mood: 'worried', ms: 1500, burst: 'ink', line: line(`${ev.kind} ${k}`) }
    case 'remove':
      return { mood: 'flip', ms: 2000, burst: 'ink', key, line: line(`removed ${k}`) }
    case 'approve':
      return { mood: 'flip', ms: 2000, key, line: line(`plan approved ${k}`) }
    case 'child': {
      const id = str(ev.id)
      return { mood: 'flip', ms: 1500, key, line: line(`session proposed ${k}${id ? `: ${id}` : ''}`) }
    }
    case 'start-failed':
      return { mood: 'worried', ms: 2500, key, line: line(`start failed ${k}`, 'bad') }
    case 'start-queued':
      return { mood: 'flip', ms: 1500, key, line: line(`start queued ${k}`) }
    case 'handoff': {
      const to = short(str(ev.to))
      return { mood: 'flip', ms: 2000, key, line: line(`handed off ${k}${to ? ` → ${to}` : ''}`) }
    }
    case 'track':
      return { mood: 'pour', ms: 2000, burst: 'batter', key, line: line(`track ${k}`) }
    // park / unpark are the events before hold / unhold: the same lines. An
    // unhold with a reason is the engine waking the item (back from hold).
    case 'hold':
    case 'park':
      return {
        mood: 'flip',
        ms: 1500,
        burst: 'zzz',
        key,
        line: line(withReason(['on hold', k], str(ev.reason))),
      }
    case 'unhold':
    case 'unpark': {
      const reason = str(ev.reason)
      if (reason) {
        return {
          mood: 'surprised',
          ms: 2000,
          burst: 'bang',
          key,
          line: line(withReason(['back from hold', k], reason), 'good'),
        }
      }
      return { mood: 'flip', ms: 1500, key, line: line(`unhold ${k}`) }
    }
    default:
      return { mood: 'idle', ms: 0, line: line(`${ev.kind} ${k}`.trim()) }
  }
}
