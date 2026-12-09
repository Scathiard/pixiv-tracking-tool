export type StarPickerValue = 0 | 1 | 2 | 3 | 4 | 5

export interface RectLike {
  left: number
  right: number
  top: number
  bottom: number
}

/**
 * Return vertical menu options from top to bottom.
 * When already rated, a clear (`0` / `×`) slot sits at the bottom just above the trigger.
 */
export function getStarPickerOptions(rating: number): StarPickerValue[] {
  return rating > 0 ? [5, 4, 3, 2, 1, 0] : [5, 4, 3, 2, 1]
}

/**
 * Resolve a touch/pointer coordinate against the vertical star picker column.
 * Returns `null` when the pointer hasn't entered the column yet or escaped horizontally.
 */
export function resolveStarPickerPointer(
  point: { x: number; y: number },
  menuRect: RectLike,
  slots: Array<{ value: StarPickerValue; rect: RectLike }>,
  horizontalTolerance = 44,
): StarPickerValue | null {
  if (!slots.length) return null
  if (
    point.x < menuRect.left - horizontalTolerance ||
    point.x > menuRect.right + horizontalTolerance
  ) {
    return null
  }
  if (point.y > menuRect.bottom) {
    return null
  }
  if (point.y < menuRect.top) {
    return slots[0]!.value
  }
  for (const slot of slots) {
    if (point.y >= slot.rect.top && point.y <= slot.rect.bottom) {
      return slot.value
    }
  }
  // Fallback between slot gaps inside menuRect: pick nearest vertical center.
  let best = slots[0]!
  let bestDistance = Math.abs(point.y - (best.rect.top + best.rect.bottom) / 2)
  for (let i = 1; i < slots.length; i++) {
    const candidate = slots[i]!
    const center = (candidate.rect.top + candidate.rect.bottom) / 2
    const distance = Math.abs(point.y - center)
    if (distance < bestDistance) {
      best = candidate
      bestDistance = distance
    }
  }
  return best.value
}

/**
 * Compute the rating change to emit (`null` means no-op).
 */
export function commitStarPickerSelection(
  currentRating: number,
  selected: StarPickerValue | null,
  mode: 'drag' | 'click',
): number | null {
  if (selected === null) return null
  if (selected === 0) {
    return currentRating === 0 ? null : 0
  }
  if (mode === 'click') {
    return selected === currentRating ? 0 : selected
  }
  return selected === currentRating ? null : selected
}
