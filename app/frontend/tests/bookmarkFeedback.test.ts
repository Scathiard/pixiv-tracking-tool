import {test} from 'node:test'
import assert from 'node:assert/strict'
import {bookmarkVisual} from '../src/state/bookmarkFeedback.ts'
import type {BookmarkState} from '../src/types.ts'
const state = {value: true, status: 'confirmed'} as BookmarkState

test('only a confirmed true state lights the heart', () => {
  assert.equal(bookmarkVisual(state).on, true)
  for (const status of ['idle', 'pending', 'failed', 'unconfirmed'] as const) {
    const visual = bookmarkVisual({...state, status})
    assert.equal(visual.on, false)
    assert.equal(visual.unverified, true)
  }
  assert.equal(bookmarkVisual({...state, value: false}).known, true)
  assert.equal(bookmarkVisual({...state, value: false}).on, false)
  assert.equal(bookmarkVisual({...state, value: null}).unverified, true)
  assert.equal(bookmarkVisual(undefined).known, false)
  assert.equal(bookmarkVisual({...state, status: 'failed'}).failed, true)
})
