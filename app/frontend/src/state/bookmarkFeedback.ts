import type { BookmarkState } from '../types'

// The heart represents confirmed server state only; no timed acknowledgement.
export function bookmarkVisual(state: BookmarkState | undefined) {
  return {
    on: state?.value === true && state.status === 'confirmed',
    known: typeof state?.value === 'boolean' && state.status === 'confirmed',
    syncing: state?.status === 'pending',
    failed: state?.status === 'failed',
    unverified: !state || state.status !== 'confirmed' || state.value === null,
  }
}
