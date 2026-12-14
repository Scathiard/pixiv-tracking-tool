import { shallowRef } from 'vue'

export interface ActiveUgoiraHandle {
  token: symbol
  workId: number
  revisionId: string | null
  ready: boolean
  playing: boolean
  frame: number
  frameCount: number
  togglePlay: () => void
  beginScrub: (frame: number) => void
  scrubTo: (frame: number) => void
  endScrub: (frame: number) => void
}

export const activeUgoira = shallowRef<ActiveUgoiraHandle | null>(null)

export function syncActiveUgoira(handle: ActiveUgoiraHandle, state: {
  suspendOriginal?: boolean
  inactive?: boolean
  streamLocked?: boolean
}) {
  if (state.suspendOriginal || !handle.ready || handle.frameCount <= 1) {
    unregisterActiveUgoira(handle.token)
    return
  }
  // Freeze both a mounted scrubber and its absence if the ZIP finishes mid-slide.
  if (state.streamLocked) return
  if (state.inactive) {
    if (state.streamLocked === undefined) unregisterActiveUgoira(handle.token)
    return
  }
  activeUgoira.value = handle
}

export function updateActiveUgoira(token: symbol, patch: Partial<Omit<ActiveUgoiraHandle, 'token'>>) {
  const current = activeUgoira.value
  if (!current || current.token !== token) return
  activeUgoira.value = { ...current, ...patch }
}

export function unregisterActiveUgoira(token: symbol) {
  if (activeUgoira.value?.token === token) {
    activeUgoira.value = null
  }
}
