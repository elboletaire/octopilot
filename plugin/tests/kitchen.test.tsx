import type { EngineInterface, RenderInput } from 'claude-code'
import { expect, test } from 'claude-code/testing'

import { engineActing, newEvents, react, readEngine, readKitchen } from '../hooks/feed'
import { COLUMNS, ROWS, encode, paint } from '../hooks/scene'

const BAND = {
  component: 'AbovePrompt',
  props: {
    hasSurvey: false,
    isWorking: false,
    maxRows: 12,
    bodyColumns: 100,
    scroll: { offset: 0, bodyRows: 12 },
    view: {},
  },
} as const

const TAKOYAKI = {
  command: 'takoyaki',
  args: '',
  origin: { kind: 'composer' },
  presentation: { isFullscreen: false, columns: 120 },
} as const

// What the engine itself draws in the band, beneath the plugin.
const engineBand = ($: EngineInterface, e: RenderInput) => {
  const { Text } = $.ui.resolve(e)
  return <Text key="engine">engine</Text>
}

test('the band stays the engine’s until the kitchen opens', async ($, on) => {
  on('ui.render', engineBand)
  const ui = await $.ui.mount({ plugin: 'octopilot', surface: 'terminal', ...BAND })
  expect(await ui.find({ key: 'kitchen' })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: 'engine' })).toBeDefined()
  await ui.unmount()
})

test('/takoyaki opens the kitchen above the prompt', async ($, on) => {
  on('ui.render', engineBand)
  on('command.run', () => ({ text: '' }))
  await $.command.run(TAKOYAKI)
  const ui = await $.ui.mount({ plugin: 'octopilot', surface: 'terminal', ...BAND })
  const raster = await ui.find({ type: 'Raster', key: 'kitchen' })
  expect(raster?.props.columns).toBe(COLUMNS)
  expect(await ui.find({ type: 'Text', text: /takoyaki kitchen/ })).toBeDefined()
  await ui.unmount()

  await $.command.run(TAKOYAKI)
  const closed = await $.ui.mount({ plugin: 'octopilot', surface: 'terminal', ...BAND })
  expect(await closed.find({ key: 'kitchen' })).toBeUndefined()
  await closed.unmount()
})

test('/octopilot:prompter opens the kitchen on its own', async ($, on) => {
  on('ui.render', engineBand)
  on('command.run', () => ({ text: '' }))
  await $.command.run({ ...TAKOYAKI, command: 'octopilot:prompter' })
  const ui = await $.ui.mount({ plugin: 'octopilot', surface: 'terminal', ...BAND })
  expect(await ui.find({ type: 'Raster', key: 'kitchen' })).toBeDefined()
  await ui.unmount()
})

test('a tracked item burns in Needs you and cooks elsewhere, whatever it last reported', () => {
  const state = JSON.stringify({
    paused: true,
    items: {
      'o/r#2': { added: 200, session: 's2', last_report: { state: 'failed' } },
      'o/r#1': { added: 100, session: 's1', last_report: { state: 'ready' } },
      'o/r#3': { added: 300 },
    },
  })
  const snapshot = JSON.stringify({
    rows: [
      { kind: 'READY', key: 'o/r#1' },
      { kind: 'WORKING', key: 'o/r#2' },
    ],
  })
  const kitchen = readKitchen(state, 400, 6, snapshot)
  expect(kitchen.paused).toBe(true)
  expect(kitchen.balls.map(b => [b.key, b.state])).toEqual([
    ['o/r#1', 'burnt'],
    ['o/r#2', 'cooking'],
    ['o/r#3', 'raw'],
  ])
  // One hole: the one that needs the user gets it, though it is not the oldest.
  const last = JSON.stringify({ rows: [{ kind: 'BLOCKED', key: 'o/r#3' }] })
  expect(readKitchen(state, 400, 1, last).balls.map(b => b.key)).toEqual(['o/r#3'])
  expect(kitchen.boxed).toEqual([])
  expect(readKitchen('not json', 0).balls).toEqual([])
})

test('only done items leave the pan for the shelf', () => {
  const items: Record<string, unknown> = {}
  for (let i = 1; i <= 8; i++) items[`o/r#${i}`] = { added: i, session: `s${i}` }
  const state = JSON.stringify({ items })
  const snapshot = JSON.stringify({
    rows: [
      { kind: 'DONE', key: 'o/r#1' },
      { kind: 'CAPPED', key: 'o/r#2' },
      { kind: 'WORKING', key: 'o/r#3' },
    ],
  })
  const kitchen = readKitchen(state, 100, 6, snapshot)
  expect(kitchen.boxed.map(b => [b.key, b.state])).toEqual([['o/r#1', 'done']])
  // CAPPED waits for the user, so it keeps its hole; the done one freed its
  // hole, so six of the seven left still fit.
  expect(kitchen.balls.map(b => [b.key, b.state])).toEqual([
    ['o/r#2', 'burnt'],
    ['o/r#3', 'cooking'],
    ['o/r#4', 'cooking'],
    ['o/r#5', 'cooking'],
    ['o/r#6', 'cooking'],
    ['o/r#7', 'cooking'],
  ])
})

test('events are read once, across a trim of the log', () => {
  const a = '{"at": 10, "kind": "tick"}'
  const b = '{"at": 10, "key": "o/r#1", "kind": "spawn"}'
  const c = '{"at": 11, "kind": "pause"}'
  const first = newEvents(`${a}\n${b}\n`, { at: 0, seen: [] })
  expect(first.events.map(e => e.kind)).toEqual(['tick', 'spawn'])

  // The log was trimmed and grew: only the new line comes through.
  const second = newEvents(`${b}\n${c}\n`, first.cursor)
  expect(second.events.map(e => e.kind)).toEqual(['pause'])
  expect(newEvents(`${b}\n${c}\n`, second.cursor).events).toEqual([])
})

test('reports set the chef’s mood', () => {
  expect(react({ at: 1, kind: 'report', key: 'o/r#1', state: 'ready' }).mood).toBe('happy')
  expect(react({ at: 1, kind: 'report', key: 'o/r#1', state: 'blocked' }).mood).toBe('sad')
  expect(react({ at: 1, kind: 'merged', key: 'o/r#1' }).burst).toBe('heart')
  expect(react({ at: 1, kind: 'spawn', key: 'o/r#1', title: 'X' }).line?.text).toBe('new order r#1 X')
})

test('a round limit and its reset show in the log', () => {
  const asked = react({ at: 1, kind: 'capped', key: 'o/r#1', why: 'rerequest', round: 3 })
  expect(asked.line?.text).toBe('round limit r#1: re-review requested')
  expect(asked.line?.tone).toBe('bad')
  expect(react({ at: 1, kind: 'capped', key: 'o/r#1', round: 3 }).line?.text).toBe('round limit r#1')
  expect(react({ at: 1, kind: 'reset-rounds', key: 'o/r#1' }).line?.text).toBe('rounds reset r#1')
})

test('holds and wake-ups show in the log, park and unpark too', () => {
  const hold = react({ at: 1, kind: 'hold', key: 'o/r#9', reason: 'waiting on review' })
  expect(hold.line).toEqual({ at: 1, text: 'on hold r#9: waiting on review', tone: 'info' })
  expect(hold.key).toBe('o/r#9')
  expect(hold.burst).toBe('zzz')
  expect(react({ at: 1, kind: 'hold', key: 'o/r#9' }).line?.text).toBe('on hold r#9')

  // The events before hold / unhold still get their lines.
  expect(react({ at: 1, kind: 'park', key: 'o/r#9' }).line?.text).toBe('on hold r#9')
  expect(react({ at: 1, kind: 'unpark', key: 'o/r#9' }).line?.text).toBe('unhold r#9')

  // An unhold with a reason is the engine waking the item.
  const woke = react({ at: 1, kind: 'unhold', key: 'o/r#9', reason: 'approved' })
  expect(woke.line).toEqual({ at: 1, text: 'back from hold r#9: approved', tone: 'good' })
  expect(woke.mood).toBe('surprised')
  expect(react({ at: 1, kind: 'unpark', key: 'o/r#9', reason: 'new commits' }).line?.text).toBe(
    'back from hold r#9: new commits',
  )
  expect(react({ at: 1, kind: 'unhold', key: 'o/r#9' }).line?.text).toBe('unhold r#9')
})

test('a held report is resting, not a failure', () => {
  const held = react({ at: 1, kind: 'report', key: 'o/r#1', state: 'held', msg: 'waiting on the API' })
  expect(held.line).toEqual({ at: 1, text: 'held r#1: waiting on the API', tone: 'info' })
  expect(held.burst).toBe('zzz')
  expect(react({ at: 1, kind: 'report', key: 'o/r#1', state: 'blocked' }).line?.tone).toBe('bad')
})

test('a held item leaves the pan for the held list, freeing its hole', () => {
  const state = JSON.stringify({
    items: {
      'o/r#1': { added: 1, session: 's1', last_report: { state: 'blocked' } },
      'o/r#2': { added: 2, last_report: { state: 'failed' } },
      'o/r#3': { added: 3, session: 's3', last_report: { state: 'held' } },
      'o/r#4': { added: 4, session: 's4' },
    },
  })
  const snapshot = JSON.stringify({
    rows: [
      { kind: 'HOLD', key: 'o/r#1' },
      { kind: 'BLOCKED', key: 'o/r#2' },
    ],
  })
  // Two holes: the held one takes none, so o/r#2 and o/r#3 get them, not o/r#4.
  const kitchen = readKitchen(state, 100, 2, snapshot)
  expect(kitchen.held.map(b => [b.key, b.state])).toEqual([['o/r#1', 'cooking']])
  expect(kitchen.balls.map(b => [b.key, b.state])).toEqual([
    ['o/r#2', 'burnt'],
    ['o/r#3', 'cooking'],
  ])
  expect(kitchen.boxed).toEqual([])
})

test('the engine’s decisions show in the kitchen’s log', () => {
  const skip = react({ at: 1, kind: 'engine-skip', key: 'budget', reason: 'act budget spent', left: 'go o/r#3' })
  expect(skip.line).toEqual({ at: 1, text: 'skipped: go o/r#3', tone: 'bad' })
  expect(skip.key).toBeUndefined()
  expect(react({ at: 1, kind: 'engine-skip', reason: 'act budget spent' }).line?.text).toBe(
    'skipped: act budget spent',
  )

  const held = react({ at: 1, kind: 'held', key: 'o/r#3', reason: 'at the cap' })
  expect(held.line).toEqual({ at: 1, text: 'held r#3: at the cap', tone: 'info' })
  expect(held.mood).toBe('worried')
  expect(react({ at: 1, kind: 'held', reason: 'kitchen closed' }).line?.text).toBe('held request: kitchen closed')

  const refused = react({ at: 1, kind: 'go-refused', key: 'o/r#8', verb: 'go', reason: 'issue is closed' })
  expect(refused.line).toEqual({ at: 1, text: 'go r#8 refused: issue is closed', tone: 'bad' })
  expect(refused.mood).toBe('sad')
  expect(react({ at: 1, kind: 'request-refused', verb: 'no', reason: 'nothing tracked' }).line).toEqual({
    at: 1,
    text: 'no refused: nothing tracked',
    tone: 'bad',
  })

  const started = react({ at: 1, kind: 'go', key: 'o/r#3', title: 'Fix the thing' })
  expect(started.line).toEqual({ at: 1, text: 'started r#3 Fix the thing', tone: 'good' })

  const handed = react({ at: 1, kind: 'handoff', key: 'o/r#3', to: 'o/r?fix-the-thing' })
  expect(handed.line).toEqual({ at: 1, text: 'handed off r#3 → r?fix-the-thing', tone: 'info' })
  expect(handed.mood).toBe('flip')
  expect(react({ at: 1, kind: 'handoff', key: 'o/r#3' }).line?.text).toBe('handed off r#3')

  // An epic's plan, as the dashboard's kitchen says it.
  expect(react({ at: 1, kind: 'child', key: 'o/r!1', id: 'labels-api' }).line?.text).toBe('session proposed r!1: labels-api')
  expect(react({ at: 1, kind: 'approve', key: 'o/r!1', ids: ['labels-api'] }).line?.text).toBe('plan approved r!1')
  expect(react({ at: 1, kind: 'start-queued', key: 'o/s!5', id: 'labels-api' }).line?.text).toBe('start queued s!5')
  expect(react({ at: 1, kind: 'child', key: 'o/r!1' }).line?.text).toBe('session proposed r!1')
  expect(react({ at: 1, kind: 'start-failed', key: 'o/s!5', reason: 'not in the registry' }).line)
    .toEqual({ at: 1, text: 'start failed s!5', tone: 'bad' })
})

test('a drafted review waits in the pan, and its draft, publish and auto-start show in the log', () => {
  const state = JSON.stringify({ items: { 'o/r#1': { added: 1, session: 's1' } } })
  const snapshot = JSON.stringify({ rows: [{ kind: 'PUBLISH', key: 'o/r#1' }] })
  expect(readKitchen(state, 100, 6, snapshot).balls.map(b => [b.key, b.state])).toEqual([['o/r#1', 'burnt']])

  const drafted = react({ at: 1, kind: 'draft', key: 'o/r#1', verdict: 'changes', comments: 3 })
  expect(drafted.line).toEqual({ at: 1, text: 'review ready r#1: request changes, 3 comments', tone: 'good' })
  expect(drafted.burst).toBe('sparkle')
  expect(react({ at: 1, kind: 'draft', key: 'o/r#1', verdict: 'approve', comments: 0 }).line?.text).toBe(
    'review ready r#1: approve',
  )
  expect(react({ at: 1, kind: 'published', key: 'o/r#1', verdict: 'approve' }).line).toEqual({
    at: 1,
    text: 'review posted r#1 (approve)',
    tone: 'good',
  })
  expect(react({ at: 1, kind: 'published', key: 'o/r#1', verdict: 'changes' }).line?.text).toBe(
    'review posted r#1 (request changes)',
  )
  expect(react({ at: 1, kind: 'draft-none', key: 'o/r#1', reason: 'already approved' }).line?.text).toBe(
    'nothing to post r#1: already approved',
  )
  expect(react({ at: 1, kind: 'go', key: 'o/r#1', title: 'Review it', auto: true }).line?.text).toBe(
    'auto-started r#1 Review it',
  )
  expect(react({ at: 1, kind: 'request', text: 'go o/r#1', auto: true }).line?.text).toBe('auto-review: go r#1')
})

test('the band follows the engine’s state while its view is fresh', () => {
  const view = (state: string, generatedAt: number) =>
    JSON.stringify({ v: 1, generated_at: generatedAt, header: { engine: { state } } })
  const acting = readEngine(view('acting', 100))
  expect(acting).toEqual({ acting: true, at: 100000 })
  expect(engineActing(acting, 100000 + 14999)).toBe(true)
  expect(engineActing(acting, 100000 + 15001)).toBeUndefined()
  expect(engineActing(readEngine(view('idle', 100)), 101000)).toBe(false)

  // No view, an older view without the engine header, or junk: the caller falls back.
  expect(readEngine('not json')).toBeUndefined()
  expect(readEngine(JSON.stringify({ v: 1, generated_at: 100, header: {} }))).toBeUndefined()
  expect(engineActing(undefined, 0)).toBeUndefined()
})

test('the scene packs into a full raster', () => {
  const words = paint({
    t: 0,
    mood: 'idle',
    balls: [{ key: 'a', state: 'cooking', ageMin: 0 }],
    boxed: [{ key: 'b', state: 'ready', ageMin: 0 }],
    holes: 6,
    isWorking: true,
    focus: 0,
    particles: [],
  })
  expect(words.length).toBe(COLUMNS * ROWS * 3)
  // 4 bytes per word, base64 of it padded to a multiple of 4.
  expect(encode(words).length).toBe(Math.ceil((words.length * 4) / 3) * 4)
  expect(encode(Uint32Array.of(0x2588, 0xff8800, 0x01000000))).toBe('iCUAAACI/wAAAAAB')
})
