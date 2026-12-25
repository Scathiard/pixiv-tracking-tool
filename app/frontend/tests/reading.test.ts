import {test} from 'node:test'
import assert from 'node:assert/strict'
import {
  LEGACY_READING_ORDER_KEY,
  ORDINARY_READING_ORDER_KEY,
  STREAM_READING_ORDER_KEY,
  loadReadingOrders,
  needsIdentityPrevious,
  RandomReadingPreparation,
  expiredReadingVisit,
  saveReadingOrder,
  type ReadingVisit,
} from '../src/state/reading.ts'
import type {PageData} from '../src/types.ts'
const page = (changes: Partial<PageData>) => ({index: 2, page: 2, previous_work_index: 0, ...changes} as PageData)
test('identity-rebased previous navigation resolves a distinct neighbor instead of current index zero', () => {
  assert.equal(needsIdentityPrevious(page({})), true)
  assert.equal(needsIdentityPrevious(page({index: 0, page: 0})), true)
  assert.equal(needsIdentityPrevious(page({index: 202, page: 2})), false)
  assert.equal(needsIdentityPrevious(page({previous_work_index: null})), false)
})

test('random preparation creates one scope list without hydrating an unrelated first work', async () => {
  const calls: string[] = [], released: string[] = []
  const visit = {session_id: 'one', total: 3, page_total: 9}
  const preparation = new RandomReadingPreparation({
    start: async query => { calls.push(`start:${query}`); return visit },
    release: item => { if (item) released.push(item.session_id) },
  })
  await Promise.all([preparation.warm('tags=blue'), preparation.warm('tags=blue')])
  assert.deepEqual(calls, ['start:tags=blue'])
  preparation.pause()
  assert.equal(preparation.peek('tags=blue'), visit, 'foreground navigation retains completed preparation')
  assert.equal(await preparation.take('tags=blue', new AbortController().signal), visit)
  preparation.clear()
  assert.deepEqual(released, [], 'the caller owns the claimed active visit')
})

test('superseded random preparation releases a late visit and cannot install it in a new scope', async () => {
  let finish!: (visit: ReadingVisit) => void
  const released: string[] = []
  const preparation = new RandomReadingPreparation({
    start: query => query === 'old' ? new Promise(resolve => { finish = resolve }) : Promise.resolve({session_id: 'new', total: 1, page_total: 1}),
    release: visit => { if (visit) released.push(visit.session_id) },
  })
  const old = preparation.warm('old')
  const rejected = assert.rejects(old)
  await preparation.warm('new')
  finish({session_id: 'old', total: 1, page_total: 1})
  await rejected
  assert.deepEqual(released, ['old'])
  assert.equal(preparation.peek('new')!.session_id, 'new')
  preparation.clear(); assert.deepEqual(released, ['old', 'new'])
  assert.equal(expiredReadingVisit(new Error('阅读范围已过期，请重新打开图库；本地作品未改变')), true)
  assert.equal(expiredReadingVisit(new Error('操作未完成（404），请重试')), true)
  assert.equal(expiredReadingVisit(new Error('无法连接本地服务')), false)
})

test('navigation cancellation and pause retain an in-flight shared random list', async () => {
  let finish!: (visit: ReadingVisit) => void
  let starts = 0, preparationAborted = false
  const released: string[] = []
  const preparation = new RandomReadingPreparation({
    start: (_query, signal) => {
      starts++; signal.addEventListener('abort', () => { preparationAborted = true })
      return new Promise(resolve => { finish = resolve })
    },
    release: visit => { if (visit) released.push(visit.session_id) },
  })
  const warm = preparation.warm('blue')
  const navigation = new AbortController()
  const first = preparation.take('blue', navigation.signal)
  navigation.abort(new DOMException('new work', 'AbortError'))
  await assert.rejects(first)
  preparation.pause()
  const second = preparation.take('blue', new AbortController().signal)
  finish({session_id: 'shared', total: 3, page_total: 9})
  await warm
  assert.equal((await second).session_id, 'shared')
  assert.equal(starts, 1)
  assert.equal(preparationAborted, false)
  assert.deepEqual(released, [])
})

test('ordinary and stream reading orders persist independently and migrate from legacy key when unset', () => {
  const memoryStorage = (seed: Record<string, string> = {}) => {
    const data = new Map(Object.entries(seed))
    return {
      data,
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => { data.set(key, value) },
    }
  }

  // Empty defaults
  const empty = memoryStorage()
  assert.deepEqual(loadReadingOrders(empty), { ordinary: 'sequential', stream: 'sequential' })

  // Legacy migration fallback when new keys are unset
  const legacy = memoryStorage({ [LEGACY_READING_ORDER_KEY]: 'random' })
  assert.deepEqual(loadReadingOrders(legacy), { ordinary: 'random', stream: 'random' })

  // Saving stream order does not mutate ordinary order or legacy key
  saveReadingOrder('stream', 'sequential', legacy)
  assert.deepEqual(loadReadingOrders(legacy), { ordinary: 'random', stream: 'sequential' })
  assert.equal(legacy.getItem(LEGACY_READING_ORDER_KEY), 'random')
  assert.equal(legacy.getItem(STREAM_READING_ORDER_KEY), 'sequential')

  // Saving ordinary order independently overrides legacy fallback
  saveReadingOrder('ordinary', 'sequential', legacy)
  assert.deepEqual(loadReadingOrders(legacy), { ordinary: 'sequential', stream: 'sequential' })
  assert.equal(legacy.getItem(ORDINARY_READING_ORDER_KEY), 'sequential')

  // Invalid stored values normalize safely to sequential
  const invalid = memoryStorage({
    [ORDINARY_READING_ORDER_KEY]: 'bogus',
    [STREAM_READING_ORDER_KEY]: 'random',
  })
  assert.deepEqual(loadReadingOrders(invalid), { ordinary: 'sequential', stream: 'random' })
})
