import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  formatBytes,
  formatPercent,
  shortSha256,
  shouldPollUpdate,
  UPDATE_INTERVAL_OPTIONS,
} from '../src/state/appUpdate.ts'

test('formatBytes and formatPercent display download metrics cleanly', () => {
  assert.equal(formatBytes(0), '0 MB')
  assert.equal(formatBytes(512 * 1024), '512 KB')
  assert.equal(formatBytes(68 * 1024 * 1024), '68.0 MB')

  assert.equal(formatPercent(0, 0), 0)
  assert.equal(formatPercent(34, 68), 50)
  assert.equal(formatPercent(100, 68), 100)
})

test('shouldPollUpdate and shortSha256 handle lifecycle states cleanly', () => {
  assert.equal(shouldPollUpdate('downloading'), true)
  assert.equal(shouldPollUpdate('verifying'), true)
  assert.equal(shouldPollUpdate('checking'), true)
  assert.equal(shouldPollUpdate('ready'), false)
  assert.equal(shouldPollUpdate('idle'), false)

  assert.equal(shortSha256(null), '无校验值')
  assert.equal(shortSha256('4449b985a4627a19fde89482d19742b133a126523233b9d5abf29fc6c6c3db26'), '4449b985…c6c3db26')
  assert.equal(UPDATE_INTERVAL_OPTIONS.some(opt => opt.hours === 24), true)
})
