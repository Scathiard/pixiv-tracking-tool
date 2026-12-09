import { test } from 'node:test'
import assert from 'node:assert/strict'
import { advanceUgoiraClock, createUgoiraScrubSession } from '../src/state/ugoiraPlayback.ts'

test('advanceUgoiraClock advances across variable delays, wraps around, and clamps large pauses', () => {
  const delays = [50, 100, 80]
  let state = { frame: 0, carryMs: 0 }

  state = advanceUgoiraClock(state, 30, delays)
  assert.deepEqual(state, { frame: 0, carryMs: 30 })

  // 30 + 30 = 60ms >= 50ms -> frame 1 with 10ms carry
  state = advanceUgoiraClock(state, 30, delays)
  assert.deepEqual(state, { frame: 1, carryMs: 10 })

  // Jump across frame 1 (100ms) and frame 2 (80ms) back to frame 0
  state = advanceUgoiraClock(state, 180, delays)
  assert.deepEqual(state, { frame: 0, carryMs: 10 })

  // Huge sleep delta (e.g. 5000ms) is clamped to <= 250ms rather than spinning thousands of frames
  const clamped = advanceUgoiraClock({ frame: 0, carryMs: 0 }, 5000, delays)
  assert.deepEqual(clamped, { frame: 0, carryMs: 20 }) // 250ms = 50 + 100 + 80 + 20 -> wraps once to frame 0 + 20ms
})

test('createUgoiraScrubSession preserves prior play/pause state across scrub gestures', () => {
  const session = createUgoiraScrubSession(true)
  assert.equal(session.playing, true)

  // Scrubbing while playing temporarily pauses and resumes on release
  session.beginScrub()
  assert.equal(session.playing, false)
  assert.equal(session.endScrub(), true)
  assert.equal(session.playing, true)

  // Explicitly pausing then scrubbing keeps it paused on release
  assert.equal(session.togglePlay(), false)
  session.beginScrub()
  assert.equal(session.playing, false)
  assert.equal(session.endScrub(), false)
  assert.equal(session.playing, false)
})
