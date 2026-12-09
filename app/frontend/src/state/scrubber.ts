export function stepToFraction(index: number, total: number): number {
  if (!Number.isFinite(total) || total <= 1) return 0
  if (!Number.isFinite(index)) return 0
  const clamped = Math.max(0, Math.min(total - 1, index))
  return clamped / (total - 1)
}

export function fractionToStep(fraction: number, total: number): number {
  if (!Number.isFinite(total) || total <= 1) return 0
  if (!Number.isFinite(fraction)) return 0
  const clamped = Math.max(0, Math.min(1, fraction))
  return Math.round(clamped * (total - 1))
}

export interface LiveScrubController {
  scrub: (index: number) => void
  commit: (index: number) => void
  cancel: () => void
}

export interface LiveScrubOptions {
  isCached: (index: number) => boolean
  navigate: (index: number) => void
  remoteDebounceMs?: number
  setTimer?: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>
  clearTimer?: (handle: ReturnType<typeof setTimeout>) => void
}

/**
 * Coordinates live reader scrubbing:
 * - Within the loaded page window, jumps immediately with zero debounce.
 * - Outside the loaded window, trails a short debounce while dragging and flushes on release.
 */
export function createLiveScrubController(options: LiveScrubOptions): LiveScrubController {
  const remoteDebounceMs = options.remoteDebounceMs ?? 120
  const schedule = options.setTimer ?? ((fn, ms) => setTimeout(fn, ms))
  const unschedule = options.clearTimer ?? (handle => clearTimeout(handle))

  let lastApplied: number | null = null
  let pendingIndex: number | null = null
  let timer: ReturnType<typeof setTimeout> | null = null

  function clearPending() {
    if (timer !== null) {
      unschedule(timer)
      timer = null
    }
    pendingIndex = null
  }

  function apply(index: number) {
    if (lastApplied === index) return
    lastApplied = index
    options.navigate(index)
  }

  function scrub(index: number) {
    clearPending()
    if (options.isCached(index)) {
      apply(index)
      return
    }
    pendingIndex = index
    timer = schedule(() => {
      const target = pendingIndex
      timer = null
      pendingIndex = null
      if (target !== null) apply(target)
    }, remoteDebounceMs)
  }

  function commit(index: number) {
    clearPending()
    apply(index)
  }

  function cancel() {
    clearPending()
    lastApplied = null
  }

  return { scrub, commit, cancel }
}
