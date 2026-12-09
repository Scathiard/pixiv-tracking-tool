import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  commitStarPickerSelection,
  getStarPickerOptions,
  resolveStarPickerPointer,
  type RectLike,
  type StarPickerValue,
} from '../src/state/starPicker.ts'

function sampleColumn(withClear: boolean): {
  menuRect: RectLike
  slots: Array<{ value: StarPickerValue; rect: RectLike }>
} {
  const values: StarPickerValue[] = withClear ? [5, 4, 3, 2, 1, 0] : [5, 4, 3, 2, 1]
  const slotHeight = 36
  const top = 100
  const slots = values.map((value, idx) => ({
    value,
    rect: {
      left: 200,
      right: 244,
      top: top + idx * slotHeight,
      bottom: top + (idx + 1) * slotHeight,
    },
  }))
  return {
    menuRect: {
      left: 200,
      right: 244,
      top,
      bottom: top + values.length * slotHeight,
    },
    slots,
  }
}

test('getStarPickerOptions omits clear slot when unrated and appends it at bottom when rated', () => {
  assert.deepEqual(getStarPickerOptions(0), [5, 4, 3, 2, 1])
  assert.deepEqual(getStarPickerOptions(3), [5, 4, 3, 2, 1, 0])
})

test('resolveStarPickerPointer maps slide positions and enforces no-op below or outside column', () => {
  const { menuRect, slots } = sampleColumn(true)
  // Finger still on bottom trigger below popup -> null (no-op)
  assert.equal(resolveStarPickerPointer({ x: 222, y: menuRect.bottom + 12 }, menuRect, slots), null)
  // Finger dragged to clear (×) slot at bottom of popup
  assert.equal(resolveStarPickerPointer({ x: 222, y: 298 }, menuRect, slots), 0)
  // Finger dragged to 1..5 stars
  assert.equal(resolveStarPickerPointer({ x: 222, y: 262 }, menuRect, slots), 1)
  assert.equal(resolveStarPickerPointer({ x: 222, y: 190 }, menuRect, slots), 3)
  assert.equal(resolveStarPickerPointer({ x: 222, y: 118 }, menuRect, slots), 5)
  // Fast flick above top slot inside horizontal band clamps to 5 stars
  assert.equal(resolveStarPickerPointer({ x: 222, y: 60 }, menuRect, slots), 5)
  // Slid far off horizontally -> null (cancel / no-op)
  assert.equal(resolveStarPickerPointer({ x: 120, y: 190 }, menuRect, slots), null)
  assert.equal(resolveStarPickerPointer({ x: 320, y: 190 }, menuRect, slots), null)
})

test('commitStarPickerSelection handles drag vs click rules consistently', () => {
  // No-op when pointer did not move onto an option
  assert.equal(commitStarPickerSelection(0, null, 'drag'), null)
  assert.equal(commitStarPickerSelection(4, null, 'drag'), null)

  // Dragging onto clear slot clears rating only when already rated
  assert.equal(commitStarPickerSelection(4, 0, 'drag'), 0)
  assert.equal(commitStarPickerSelection(0, 0, 'drag'), null)

  // Dragging onto same star preserves rating (no-op); different star updates
  assert.equal(commitStarPickerSelection(3, 3, 'drag'), null)
  assert.equal(commitStarPickerSelection(3, 5, 'drag'), 5)

  // Desktop clicking current star toggles clear; clicking other star sets; clicking × clears
  assert.equal(commitStarPickerSelection(3, 3, 'click'), 0)
  assert.equal(commitStarPickerSelection(3, 4, 'click'), 4)
  assert.equal(commitStarPickerSelection(3, 0, 'click'), 0)
})
