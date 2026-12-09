import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createLiveScrubController, fractionToStep, stepToFraction } from '../src/state/scrubber.ts'

test('stepToFraction and fractionToStep map boundaries cleanly', () => {
  assert.equal(stepToFraction(0, 1), 0)
  assert.equal(stepToFraction(0, 10), 0)
  assert.equal(stepToFraction(9, 10), 1)
  assert.equal(stepToFraction(99, 10), 1)
  assert.equal(stepToFraction(-3, 10), 0)

  assert.equal(fractionToStep(0.5, 1), 0)
  assert.equal(fractionToStep(0, 5), 0)
  assert.equal(fractionToStep(0.5, 5), 2)
  assert.equal(fractionToStep(1, 5), 4)
  assert.equal(fractionToStep(1.4, 5), 4)
  assert.equal(fractionToStep(-0.2, 5), 0)
})

test('live scrub controller jumps cached pages immediately and debounces uncached hops', () => {
  const navigated: number[] = []
  let nextHandle = 1
  const pending = new Map<number, () => void>()

  const controller = createLiveScrubController({
    isCached: index => index >= 0 && index < 64,
    navigate: index => navigated.push(index),
    remoteDebounceMs: 120,
    setTimer: fn => {
      const id = nextHandle++
      pending.set(id, fn)
      return id as unknown as ReturnType<typeof setTimeout>
    },
    clearTimer: handle => {
      pending.delete(handle as unknown as number)
    },
  })

  // Cached pages inside current window navigate synchronously on every unique step
  controller.scrub(5)
  controller.scrub(5) // deduplicated
  controller.scrub(12)
  assert.deepEqual(navigated, [5, 12])
  assert.equal(pending.size, 0)

  // Scrubbing beyond cached 64-page window debounces intermediate stops
  controller.scrub(90)
  controller.scrub(120)
  controller.scrub(150)
  assert.deepEqual(navigated, [5, 12])
  assert.equal(pending.size, 1)

  // Moving back into cached window cancels uncached timer and jumps immediately
  controller.scrub(30)
  assert.deepEqual(navigated, [5, 12, 30])
  assert.equal(pending.size, 0)

  // Releasing on an uncached page flushes immediately without waiting for timer
  controller.scrub(180)
  assert.equal(pending.size, 1)
  controller.commit(185)
  assert.equal(pending.size, 0)
  assert.deepEqual(navigated, [5, 12, 30, 185])

  // Cancel clears timers and resets deduplication state
  controller.scrub(200)
  assert.equal(pending.size, 1)
  controller.cancel()
  assert.equal(pending.size, 0)
  controller.commit(185)
  assert.deepEqual(navigated, [5, 12, 30, 185, 185])
})
