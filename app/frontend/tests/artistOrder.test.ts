import assert from 'node:assert/strict'
import {test} from 'node:test'
import {artistSortPreference, dropIndex, moveArtist} from '../src/state/artistOrder.ts'

test('artist page defaults to latest and restores only known sorts', () => {
  for (const bad of [null, '', 'toString', 'unknown']) assert.equal(artistSortPreference(bad), 'added_desc')
  for (const sort of ['added_desc', 'added_asc', 'name', 'custom']) assert.equal(artistSortPreference(sort), sort)
})

test('move across page boundary, cancel, move to top and preserve original', () => {
  const original = Array.from({length: 105}, (_, i) => i + 1)
  const moved = moveArtist(original, 49, 51)
  assert.deepEqual(moved.slice(48, 53), [49, 51, 52, 50, 53])
  assert.deepEqual(moveArtist(moved, 51, 49), original)
  assert.deepEqual(moveArtist(original, 104, 0), [105, ...original.slice(0, 104)])
  assert.deepEqual(original.slice(49, 51), [50, 51])
  assert.equal(moveArtist(original, 0, -1), original)
  assert.equal(moveArtist(original, 104, 105), original)
})

test('pointer targets follow the scrolled list and stop at both edges', () => {
  assert.equal(dropIndex(119, 120, 58, 60), 0)
  assert.equal(dropIndex(178, 120, 58, 60), 1)
  assert.equal(dropIndex(121, 120 - 51 * 58, 58, 60), 51)
  assert.equal(dropIndex(800, 120 - 51 * 58, 58, 60), 59)
})
