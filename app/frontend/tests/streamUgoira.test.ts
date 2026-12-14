import {afterEach, test} from 'node:test'
import assert from 'node:assert/strict'
import {activeUgoira, syncActiveUgoira, unregisterActiveUgoira, updateActiveUgoira,
  type ActiveUgoiraHandle} from '../src/state/activeUgoira.ts'

function player(workId: number, playing = true): ActiveUgoiraHandle {
  return {
    token: Symbol(), workId, revisionId: null, ready: true, playing, frame: 4, frameCount: 12,
    togglePlay() {}, beginScrub() {}, scrubTo() {}, endScrub() {},
  }
}
const current = {streamLocked: false}
const locked = {streamLocked: true, inactive: true}
afterEach(() => { activeUgoira.value = null })

for (const playing of [true, false]) {
  test(`stream keeps the ${playing ? 'playing' : 'paused'} scrubber through a slide, sheet or bounce`, () => {
    const original = player(1, playing)
    syncActiveUgoira(original, current)
    syncActiveUgoira({...original}, locked)
    assert.equal(activeUgoira.value, original)
    syncActiveUgoira({...original}, current)
    assert.equal(activeUgoira.value?.playing, playing)
    assert.equal(activeUgoira.value?.frame, 4)
    syncActiveUgoira(original, {...locked, suspendOriginal: true})
    assert.equal(activeUgoira.value, null)
  })
}

test('late ZIP cannot insert a scrubber mid-slide, but can show after a cancelled slide', () => {
  const late = player(2)
  syncActiveUgoira(late, {streamLocked: true})
  assert.equal(activeUgoira.value, null)
  syncActiveUgoira(late, locked)
  assert.equal(activeUgoira.value, null)
  syncActiveUgoira(late, current)
  assert.equal(activeUgoira.value, late)
})

test('only the active slot owns playback regardless of suspension and cleanup order', () => {
  const old = player(3), next = player(4)
  syncActiveUgoira(old, current)
  syncActiveUgoira(next, {...current, suspendOriginal: true})
  assert.equal(activeUgoira.value, old)
  syncActiveUgoira(old, locked)
  syncActiveUgoira(next, current)
  syncActiveUgoira(old, {...current, suspendOriginal: true})
  updateActiveUgoira(old.token, {frame: 9})
  unregisterActiveUgoira(old.token)
  assert.equal(activeUgoira.value, next)
})

test('GIF fallback and single-frame media have no playback controls', () => {
  const gif = player(5)
  syncActiveUgoira({...gif, ready: false, frameCount: 0}, current)
  assert.equal(activeUgoira.value, null)
  syncActiveUgoira({...gif, frameCount: 1}, current)
  assert.equal(activeUgoira.value, null)
})

test('ordinary reader still releases and reacquires playback around zoom', () => {
  const ordinary = player(6, false)
  syncActiveUgoira(ordinary, {})
  assert.equal(activeUgoira.value, ordinary)
  syncActiveUgoira(ordinary, {inactive: true})
  assert.equal(activeUgoira.value, null)
  syncActiveUgoira(ordinary, {inactive: false})
  assert.equal(activeUgoira.value, ordinary)
})
