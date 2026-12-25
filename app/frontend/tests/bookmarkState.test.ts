import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {stripTypeScriptTypes} from 'node:module'
import vm from 'node:vm'
import {acceptsBookmarkUpdate, hasKnownBookmarkFact, nextBookmarkIntent} from '../src/state/bookmarkRules.ts'

const initial = (id: number) => ({work_id: id, operation_id: null, status: 'confirmed', desired: null,
  value: false, confirmed_at: '2026-10-19T00:00:00Z', error: null, version: 1,
  cached: true, verified: true, fact_account_id: 'synthetic', current_account_id: 'synthetic', account_epoch: 10})
type Transport = (path: string, body?: any) => Promise<any>
function fixture(api: Transport, write: Transport) {
  let now = 100000, nextTimer = 0, nextRequest = 0
  const timers = new Map<number, {at: number; callback: () => void}>()
  const window = {setTimeout(callback: () => void, delay: number) {
    const id = ++nextTimer; timers.set(id, {at: now + delay, callback}); return id
  }, clearTimeout(id: number) {timers.delete(id)}}
  const context = vm.createContext({api, write, window, clearTimeout: window.clearTimeout,
    document: {hidden: false}, AbortController, Error,
    Date: class extends Date {static now() {return now}}, reactive: (value: unknown) => value,
    acceptsBookmarkUpdate, hasKnownBookmarkFact, nextBookmarkIntent, requestId: () => `request-${++nextRequest}`})
  const source = stripTypeScriptTypes(readFileSync(new URL('../src/state/bookmarks.ts', import.meta.url), 'utf8'))
    .replace(/^import .*$/gm, '').replace(/^export /gm, '')
  vm.runInContext(source + '\nglobalThis.subject = {ingestBookmark, syncBookmark, readBookmark, toggleBookmark, addBookmark, bookmarkState, bookmarkBusy, bookmarkWriting, resumeBookmarkPolling, refreshBookmark, cancelBookmarkRefresh, onBookmarkMessage, syncRecentBookmarks}', context)
  const drain = async () => {for (let i = 0; i < 25; i++) await Promise.resolve()}
  return {s: context.subject, drain, timers, async advance(delta: number) {
    const target = now + delta
    for (;;) {
      const due = [...timers].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at)[0]
      if (!due) break
      now = due[1].at; timers.delete(due[0]); due[1].callback(); await drain()
    }
    now = target; await drain()
  }}
}

test('background reads and unknown states never swallow explicit write intent', async () => {
  for (const status of ['confirmed', 'pending', 'unconfirmed', 'idle']) {
    const requests: any[] = []
    const f = fixture(async () => new Promise(() => {}), async (path, body) => {
      if (path.includes('/refresh')) return new Promise(() => {})
      requests.push({path, body})
      return {...initial(1), version: 3, status: 'pending', operation_id: 'accepted-write', kind: 'write', desired: true}
    })
    f.s.ingestBookmark(1, {...initial(1), status, kind: status === 'pending' ? 'refresh' : null})
    void f.s.syncBookmark(1, true)
    await f.s.toggleBookmark(1)
    await f.s.addBookmark(1)
    assert.equal(requests.length, 2)
    assert.equal(requests[0].path, '/api/works/1/bookmark')
    assert.equal(requests[0].body.desired, true)
    assert.equal(requests[0].body.expected_account_id, 'synthetic')
    assert.notEqual(requests[0].body.request_id, requests[1].body.request_id)
  }
})

test('each explicit click posts while another click awaits its receipt; no premature solid heart', async () => {
  const releases: ((value: unknown) => void)[] = [], requests: any[] = []
  const f = fixture(async () => new Promise(() => {}), async (path, body) => {
    requests.push({path, body})
    return new Promise(resolve => {releases.push(resolve)})
  })
  f.s.ingestBookmark(4, {...initial(4), value: true})
  const first = f.s.toggleBookmark(4), second = f.s.toggleBookmark(4)
  assert.equal(f.s.bookmarkState(4).status, 'pending')
  assert.equal(requests.length, 2)
  assert.equal(requests[0].body.desired, false)
  assert.equal(requests[1].body.desired, false)
  assert.notEqual(requests[0].body.request_id, requests[1].body.request_id)
  releases[1]({...initial(4), version: 3, operation_id: 'second'})
  await second
  assert.equal(f.s.bookmarkState(4).status, 'pending')
  releases[0]({...initial(4), value: true, version: 2, operation_id: 'first'})
  await first
  assert.equal(f.s.bookmarkState(4).value, false)
  assert.equal(f.s.bookmarkState(4).version, 3)
  assert.equal(f.s.bookmarkState(4).status, 'confirmed')
})

test('transport failure is immediate and the next click still posts with a new request ID', async () => {
  const paths: string[] = []
  const f = fixture(async () => new Promise(() => {}), async path => {paths.push(path); throw new Error('synthetic transport failure')})
  f.s.ingestBookmark(2, initial(2))
  await assert.rejects(f.s.toggleBookmark(2), /synthetic transport failure/)
  assert.equal(f.s.bookmarkState(2).status, 'unconfirmed')
  f.s.ingestBookmark(2, initial(2))
  assert.equal(f.s.bookmarkState(2).local_unknown, true)
  await assert.rejects(f.s.toggleBookmark(2), /synthetic transport failure/)
  assert.deepEqual(paths, ['/api/works/2/bookmark', '/api/works/2/bookmark'])
})

test('existing operation-result polling emits already-in-state and actionable failures once', async () => {
  for (const [status, phase, error, expected] of [
    ['confirmed', 'already_in_state', null, '已在收藏中'],
    ['failed', 'finished', '请求过于频繁，请稍后重试', '请求过于频繁'],
  ] as const) {
    const messages: any[] = []
    const result = {...initial(3), version: 2, operation_id: 'write', kind: 'write', desired: true, status, phase, error}
    const f = fixture(async path => {assert.equal(path, '/api/bookmark-operations/write'); return result}, async () => ({...result, status: 'pending'}))
    f.s.ingestBookmark(3, initial(3)); f.s.onBookmarkMessage((message: any) => messages.push(message))
    await f.s.toggleBookmark(3)
    await f.advance(900)
    assert.equal(messages.length, 1)
    assert.match(messages[0].text, new RegExp(expected))
    assert.equal(messages[0].kind, status === 'failed' ? 'error' : 'info')
    f.s.ingestBookmark(3, result)
    assert.equal(messages.length, 1)
    assert.equal(f.timers.size, 0)
  }
})

test('150ms automatic refresh cancels work already passed and explicit departure cancels remaining timer', async () => {
  const paths: string[] = []
  const f = fixture(async () => initial(1), async path => {paths.push(path); return initial(2)})
  f.s.refreshBookmark(1)
  await f.advance(100)
  f.s.refreshBookmark(2)
  await f.advance(149)
  assert.equal(paths.length, 0)
  await f.advance(1)
  assert.deepEqual(paths, ['/api/works/2/bookmark/refresh?automatic=1'])
  f.s.refreshBookmark(3); f.s.cancelBookmarkRefresh()
  await f.advance(1000)
  assert.equal(paths.length, 1)
  await f.s.syncRecentBookmarks()
  assert.equal(paths.at(-1), '/api/bookmarks/sync-recent')
})

test('automatic refresh enforces 10s cooldown per work and allows recheck afterwards', async () => {
  const paths: string[] = []
  const f = fixture(async () => initial(1), async path => {paths.push(path); return initial(1)})
  f.s.ingestBookmark(1, initial(1))
  f.s.refreshBookmark(1)
  await f.advance(150)
  assert.equal(paths.length, 1)
  f.s.refreshBookmark(1)
  await f.advance(9849)
  assert.equal(paths.length, 1)
  await f.advance(200)
  f.s.refreshBookmark(1)
  await f.advance(150)
  assert.deepEqual(paths, ['/api/works/1/bookmark/refresh?automatic=1', '/api/works/1/bookmark/refresh?automatic=1'])
})

test('ingestBookmark upgrades cached bookmark state when a newer server version arrives', () => {
  const f = fixture(async () => initial(5), async () => initial(5))
  f.s.ingestBookmark(5, {...initial(5), version: 1, value: false})
  assert.equal(f.s.bookmarkState(5).value, false)
  f.s.ingestBookmark(5, {...initial(5), version: 2, value: true})
  assert.equal(f.s.bookmarkState(5).value, true)
  f.s.ingestBookmark(5, {...initial(5), version: 1, value: false})
  assert.equal(f.s.bookmarkState(5).value, true)
})

test('clicking a verified bookmarked work while a background refresh is pending submits unbookmark', async () => {
  const requests: any[] = []
  const f = fixture(async () => new Promise(() => {}), async (path, body) => {
    requests.push({path, body})
    return {...initial(9), value: true, version: 3, status: 'pending', operation_id: 'op-9', kind: 'write', desired: false}
  })
  f.s.ingestBookmark(9, {...initial(9), value: true, verified: true, status: 'pending', kind: 'refresh', operation_id: 'refresh-9'})
  await f.s.toggleBookmark(9)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].path, '/api/works/9/bookmark')
  assert.equal(requests[0].body.desired, false)
})
