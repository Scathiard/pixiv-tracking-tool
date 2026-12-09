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

export function registerActiveUgoira(handle: ActiveUgoiraHandle) {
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
