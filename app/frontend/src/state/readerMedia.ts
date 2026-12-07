import { readonly, ref, watch } from 'vue'

export interface ReaderImage {
  src: string | null
  preview?: string | null
}

export const DEFAULT_UNDERLAY_DELAY_MS = 300
export const MAX_UNDERLAY_DELAY_MS = 5000
export const UNDERLAY_DELAY_STORAGE_KEY = 'pixiv_tracker_underlay_delay_ms'

export function normalizeUnderlayDelay(value: unknown): number {
  const num = typeof value === 'number' ? value : typeof value === 'string' && value.trim() !== '' ? Number(value) : NaN
  if (!Number.isFinite(num)) return DEFAULT_UNDERLAY_DELAY_MS
  return Math.max(0, Math.min(MAX_UNDERLAY_DELAY_MS, Math.round(num)))
}

function browserStorage() {
  try { return globalThis.localStorage }
  catch { return undefined }
}

export function createUnderlayDelayPreference(storage: Pick<Storage, 'getItem' | 'setItem'> | undefined = browserStorage()) {
  const value = ref<number>(DEFAULT_UNDERLAY_DELAY_MS)
  function syncFromStorage() {
    try {
      const raw = storage?.getItem(UNDERLAY_DELAY_STORAGE_KEY)
      value.value = raw === null || raw === undefined ? DEFAULT_UNDERLAY_DELAY_MS : normalizeUnderlayDelay(raw)
    } catch {
      value.value = DEFAULT_UNDERLAY_DELAY_MS
    }
  }
  syncFromStorage()

  function get(): number {
    return value.value
  }

  function set(ms: unknown): boolean {
    const normalized = normalizeUnderlayDelay(ms)
    value.value = normalized
    try {
      storage?.setItem(UNDERLAY_DELAY_STORAGE_KEY, String(normalized))
      return true
    } catch {
      return false
    }
  }

  function reset(): void {
    value.value = DEFAULT_UNDERLAY_DELAY_MS
  }

  return {value: readonly(value), get, set, reset}
}

export const underlayDelayPreference = createUnderlayDelayPreference()

export function readerPreview({src, preview}: ReaderImage): string | null {
  return src && preview && src !== preview ? preview : null
}

export function activeOriginalSrc(
  src: string | null,
  suspendOriginal = false,
  originalLoaded = false,
): string | null {
  if (!src) return null
  if (suspendOriginal && !originalLoaded) return null
  return src
}

export function useDelayedPreview(
  revision: () => number,
  pending: () => string | null,
  delayMs: () => number = () => underlayDelayPreference.value.value,
) {
  const visible = ref<string | null>(null)
  watch([revision, pending, delayMs], ([, preview, rawDelay], _, onCleanup) => {
    visible.value = null
    if (!preview) return
    const delay = normalizeUnderlayDelay(rawDelay)
    if (delay <= 0) {
      visible.value = preview
      return
    }
    const timer = setTimeout(() => { visible.value = preview }, delay)
    onCleanup(() => clearTimeout(timer))
  }, {immediate: true, flush: 'sync'})
  return visible
}
