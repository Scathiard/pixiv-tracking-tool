import { ref, watch } from 'vue'

export interface ReaderImage {
  src: string | null
  preview?: string | null
}

export function readerPreview({src, preview}: ReaderImage): string | null {
  return src && preview && src !== preview ? preview : null
}

export function useDelayedPreview(revision: () => number, pending: () => string | null) {
  const visible = ref<string | null>(null)
  watch([revision, pending], ([, preview], _, onCleanup) => {
    visible.value = null
    if (!preview) return
    const timer = setTimeout(() => { visible.value = preview }, 120)
    onCleanup(() => clearTimeout(timer))
  }, {immediate: true, flush: 'sync'})
  return visible
}
