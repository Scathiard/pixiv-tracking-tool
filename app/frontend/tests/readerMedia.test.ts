import { test } from 'node:test'
import assert from 'node:assert/strict'
import { effectScope, ref } from 'vue'
import { preparePageDisplay, prepareStreamDisplay } from '../src/api.ts'
import {
  DEFAULT_UNDERLAY_DELAY_MS,
  activeOriginalSrc,
  createUnderlayDelayPreference,
  normalizeUnderlayDelay,
  readerPreview,
  underlayDelayPreference,
  useDelayedPreview,
} from '../src/state/readerMedia.ts'

test('fast loads hide the underlay, slow loads wait 300 ms by default, and replacement starts a new delay', t => {
  t.mock.timers.enable({apis: ['setTimeout']})
  underlayDelayPreference.reset()
  const scope = effectScope()
  const revision = ref(0)
  const pending = ref<string | null>('/images/first.webp')
  const visible = scope.run(() => useDelayedPreview(() => revision.value, () => pending.value))!
  try {
    assert.equal(DEFAULT_UNDERLAY_DELAY_MS, 300)
    t.mock.timers.tick(299)
    assert.equal(visible.value, null)
    pending.value = null
    t.mock.timers.tick(1)
    assert.equal(visible.value, null)

    pending.value = '/images/first.webp'
    t.mock.timers.tick(300)
    assert.equal(visible.value, pending.value)
    revision.value++
    assert.equal(visible.value, null)
    t.mock.timers.tick(299)
    pending.value = '/images/second.webp'
    t.mock.timers.tick(1)
    assert.equal(visible.value, null)
    t.mock.timers.tick(299)
    assert.equal(visible.value, pending.value)
    pending.value = null
    assert.equal(visible.value, null)
  } finally { scope.stop(); underlayDelayPreference.reset() }
})

test('underlay delay preference supports 0 ms immediate reveal, custom delays, clamping, and fallback', t => {
  t.mock.timers.enable({apis: ['setTimeout']})
  const stored = new Map<string, string>()
  const storage = {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => { stored.set(key, value) },
  }
  const pref = createUnderlayDelayPreference(storage)
  assert.equal(pref.get(), 300)
  assert.equal(normalizeUnderlayDelay(-20), 0)
  assert.equal(normalizeUnderlayDelay(99999), 5000)
  assert.equal(normalizeUnderlayDelay('abc'), 300)

  assert.equal(pref.set(500), true)
  assert.equal(createUnderlayDelayPreference(storage).get(), 500)

  const scope = effectScope()
  const revision = ref(0)
  const pending = ref<string | null>('/images/custom.webp')
  const visible = scope.run(() => useDelayedPreview(() => revision.value, () => pending.value, () => pref.value.value))!
  try {
    t.mock.timers.tick(499)
    assert.equal(visible.value, null)
    t.mock.timers.tick(1)
    assert.equal(visible.value, '/images/custom.webp')

    pref.set(0)
    revision.value++
    assert.equal(visible.value, '/images/custom.webp')
  } finally { scope.stop() }
})

test('the reader can mount a slow original with its own preview and still honours navigation cancellation', async () => {
  const original = '/images/illustration.png'
  const page = {src: original, preview: '/images/illustration.webp'}
  assert.equal(readerPreview({src: null, preview: page.preview}), null)
  assert.equal(readerPreview({src: original, preview: original}), null)
  const controller = new AbortController()
  // There is no Image constructor in Node. This path leaves the original to the mounted component.
  await preparePageDisplay(page, controller.signal)
  controller.abort()
  await assert.rejects(preparePageDisplay(page, controller.signal), {name: 'AbortError'})
})

test('activeOriginalSrc suspends uncached originals while retaining already loaded images', () => {
  assert.equal(activeOriginalSrc(null, false, false), null)
  assert.equal(activeOriginalSrc('/images/1.png', false, false), '/images/1.png')
  assert.equal(activeOriginalSrc('/images/1.png', true, false), null)
  assert.equal(activeOriginalSrc('/images/1.png', true, true), '/images/1.png')
})

test('prepareStreamDisplay skips wait with preview, bounds wait without preview, and releases aborted sockets', async () => {
  const OriginalImage = globalThis.Image
  let constructed = 0
  let clearedSrc: string | null = null
  let mode: 'hang' | 'error' = 'hang'
  class MockImage {
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    naturalWidth = 0
    naturalHeight = 0
    #src = ''
    set src(value: string) {
      this.#src = value
      if (value === '') { clearedSrc = value; return }
      constructed++
      if (mode === 'error') queueMicrotask(() => this.onerror?.())
    }
    get src() { return this.#src }
    removeAttribute(name: string) { if (name === 'src') this.#src = '' }
  }
  ;(globalThis as {Image: unknown}).Image = MockImage
  try {
    const controller = new AbortController()
    await prepareStreamDisplay({src: '/images/fast.png', preview: '/images/fast-thumb.webp'}, controller.signal, 30)
    assert.equal(constructed, 0)

    mode = 'hang'
    await prepareStreamDisplay({src: '/images/slow-no-preview.png', preview: null}, controller.signal, 25)
    assert.equal(constructed, 1)
    assert.equal(clearedSrc, '')

    mode = 'error'
    await assert.rejects(
      prepareStreamDisplay({src: '/images/broken-no-preview.png', preview: null}, controller.signal, 500),
      /目标图片未能载入/,
    )
  } finally {
    ;(globalThis as {Image: unknown}).Image = OriginalImage
  }
})
