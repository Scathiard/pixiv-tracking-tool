import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {bookmarkVisual} from '../src/state/bookmarkFeedback.ts'
import type {BookmarkState} from '../src/types.ts'

const confirmedOn = {
  value: true,
  status: 'confirmed',
  verified: true,
  fact_account_id: 'account-a',
  current_account_id: 'account-a',
} as BookmarkState

const confirmedOff = {
  ...confirmedOn,
  value: false,
} as BookmarkState

test('verified solid and hollow hearts remain visible while verifying or after a failed write', () => {
  assert.deepEqual(bookmarkVisual(confirmedOn), {
    on: true, known: true, syncing: false, failed: false, unverified: false, mode: 'on',
  })
  assert.deepEqual(bookmarkVisual(confirmedOff), {
    on: false, known: true, syncing: false, failed: false, unverified: false, mode: 'off',
  })

  assert.deepEqual(bookmarkVisual({...confirmedOn, status: 'pending', kind: 'refresh'}), {
    on: true, known: true, syncing: true, failed: false, unverified: false, mode: 'on-verifying',
  })
  assert.deepEqual(bookmarkVisual({...confirmedOff, status: 'pending', kind: 'write'}), {
    on: false, known: true, syncing: true, failed: false, unverified: false, mode: 'off-verifying',
  })

  assert.deepEqual(bookmarkVisual({...confirmedOn, status: 'failed'}), {
    on: true, known: true, syncing: false, failed: true, unverified: false, mode: 'on',
  })
  assert.deepEqual(bookmarkVisual({...confirmedOff, status: 'failed'}), {
    on: false, known: true, syncing: false, failed: true, unverified: false, mode: 'off',
  })
})

test('unverified, unknown, idle, local_unknown, or account-mismatched states never light the heart', () => {
  for (const status of ['idle', 'unconfirmed'] as const) {
    const visual = bookmarkVisual({...confirmedOn, status})
    assert.equal(visual.on, false)
    assert.equal(visual.known, false)
    assert.equal(visual.unverified, true)
    assert.equal(visual.mode, 'unknown')
  }
  assert.deepEqual(bookmarkVisual({...confirmedOn, verified: false, status: 'pending'}), {
    on: false, known: false, syncing: true, failed: false, unverified: true, mode: 'unknown-verifying',
  })
  assert.deepEqual(bookmarkVisual({...confirmedOn, local_unknown: true, status: 'pending'}), {
    on: false, known: false, syncing: true, failed: false, unverified: true, mode: 'unknown-verifying',
  })
  assert.deepEqual(bookmarkVisual({...confirmedOn, fact_account_id: 'other', status: 'pending'}), {
    on: false, known: false, syncing: true, failed: false, unverified: true, mode: 'unknown-verifying',
  })
  assert.equal(bookmarkVisual({...confirmedOn, value: null}).unverified, true)
  assert.equal(bookmarkVisual(undefined).known, false)
  assert.equal(bookmarkVisual(undefined).mode, 'unknown')
})

test('bookmark sync ring CSS enforces a fixed centered circle independent of button aspect ratio', () => {
  const css = readFileSync(new URL('../src/style.css', import.meta.url), 'utf8')
  const match = css.match(/\.bookmark-sync-ring\{([^}]+)\}/)
  assert.ok(match, 'expected .bookmark-sync-ring rule in style.css')
  const body = match[1]
  assert.match(body, /width:\s*30px/)
  assert.match(body, /height:\s*30px/)
  assert.match(body, /aspect-ratio:\s*1/)
  assert.doesNotMatch(body, /inset:\s*6px/)
})
