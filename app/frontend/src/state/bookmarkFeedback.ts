import type { BookmarkState } from '../types'
import { hasKnownBookmarkFact, showsBookmarkFact } from './bookmarkRules.ts'

export type BookmarkVisualMode =
  | 'on'
  | 'off'
  | 'on-verifying'
  | 'off-verifying'
  | 'unknown'
  | 'unknown-verifying'

// Preserve previously verified solid/hollow hearts while verifying or after a
// failed write, while never prematurely lighting an unconfirmed bookmark.
export function bookmarkVisual(state: BookmarkState | undefined) {
  const known = hasKnownBookmarkFact(state)
  const on = showsBookmarkFact(state)
  const syncing = state?.status === 'pending'
  const failed = state?.status === 'failed'
  const unverified = !known
  const mode: BookmarkVisualMode = known
    ? (on ? (syncing ? 'on-verifying' : 'on') : (syncing ? 'off-verifying' : 'off'))
    : (syncing ? 'unknown-verifying' : 'unknown')
  return { on, known, syncing, failed, unverified, mode }
}
