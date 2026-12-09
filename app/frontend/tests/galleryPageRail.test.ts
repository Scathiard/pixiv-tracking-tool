import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  computeVirtualPage,
  GALLERY_RAIL_PAGE_SIZE,
  pointerRatioToPage,
  virtualPageStartOffset,
} from '../src/state/galleryPageRail.ts'

test('computeVirtualPage computes 1-based virtual page and clamps bounds', () => {
  assert.deepEqual(computeVirtualPage(0, 180), { current: 1, totalPages: 3 })
  assert.deepEqual(computeVirtualPage(59, 180), { current: 1, totalPages: 3 })
  assert.deepEqual(computeVirtualPage(60, 180), { current: 2, totalPages: 3 })
  assert.deepEqual(computeVirtualPage(179, 180), { current: 3, totalPages: 3 })
  assert.deepEqual(computeVirtualPage(999, 180), { current: 3, totalPages: 3 })
  assert.deepEqual(computeVirtualPage(-5, 180), { current: 1, totalPages: 3 })
})

test('virtualPageStartOffset aligns offset to grid column boundary and clamps total', () => {
  assert.deepEqual(virtualPageStartOffset(1, 500, 5), { offset: 0, anchor: 0 })
  // page 2 starts at 60; 60 / 5 = 12 -> offset 60
  assert.deepEqual(virtualPageStartOffset(2, 500, 5), { offset: 60, anchor: 60 })
  // With 4 columns, page 3 starts at 120 -> 120 / 4 = 30 -> offset 120; page 2 with 7 columns starts at 60 -> floor(60/7)*7 = 56
  assert.deepEqual(virtualPageStartOffset(2, 500, 7), { offset: 56, anchor: 60 })
  // Clamps above max page cleanly
  assert.deepEqual(virtualPageStartOffset(999, 125, 5), { offset: 120, anchor: 120 })
  assert.equal(GALLERY_RAIL_PAGE_SIZE, 60)
})

test('pointerRatioToPage maps [0, 1] ratios to 1..totalPages', () => {
  assert.equal(pointerRatioToPage(0, 10), 1)
  assert.equal(pointerRatioToPage(1, 10), 10)
  assert.equal(pointerRatioToPage(0.5, 11), 6)
  assert.equal(pointerRatioToPage(-1, 10), 1)
  assert.equal(pointerRatioToPage(2, 10), 10)
})
