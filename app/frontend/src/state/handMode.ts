import { readonly, ref } from 'vue'

export type HandMode = 'right' | 'left'
const key = 'pixiv-local-hand-mode'

function browserStorage() {
  try { return globalThis.localStorage }
  catch { return undefined }
}

export function createHandMode(storage: Pick<Storage, 'getItem' | 'setItem'> | undefined = browserStorage()) {
  const value = ref<HandMode>('right')
  try { if (storage?.getItem(key) === 'left') value.value = 'left' }
  catch { /* The default still works when storage is blocked. */ }

  function set(mode: HandMode) {
    value.value = mode
    try { storage?.setItem(key, mode) }
    catch { /* Keep the choice for the current tab. */ }
  }
  return {value: readonly(value), set}
}

export const readerHand = createHandMode()
