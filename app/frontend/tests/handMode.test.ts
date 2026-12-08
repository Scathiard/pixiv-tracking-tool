import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHandMode } from '../src/state/handMode.ts'

test('hand mode updates immediately and reloads only in the browser that set it', () => {
  const browser = new Map<string, string>()
  const storage = {
    getItem: (key: string) => browser.get(key) ?? null,
    setItem: (key: string, value: string) => { browser.set(key, value) },
  }
  const mode = createHandMode(storage)
  assert.equal(mode.value.value, 'right')
  mode.set('left')
  assert.equal(mode.value.value, 'left')
  assert.equal(createHandMode(storage).value.value, 'left')
  assert.equal(createHandMode({getItem: () => 'invalid', setItem: () => undefined}).value.value, 'right')
  mode.set('right')
  assert.equal(createHandMode(storage).value.value, 'right')
})

test('a browser with blocked storage can still switch modes for the current tab', () => {
  const blocked = () => { throw new Error('storage is disabled') }
  const mode = createHandMode({getItem: blocked, setItem: blocked})
  mode.set('left')
  assert.equal(mode.value.value, 'left')
})
