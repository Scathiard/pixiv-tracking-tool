<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { mediaPlaceholder, type ArchiveState, type ProcessingState, type RecoveryState } from './types'
import { ImageTaps } from './state/imageTaps'
import { activeOriginalSrc, readerPreview, useDelayedPreview } from './state/readerMedia'
import { mediaObservation } from './diagnostics'
const props = defineProps<{src: string | null; preview?: string | null; state?: string; label: string; thumbnail?: boolean; width?: number; height?: number; recovery?: RecoveryState | null; processing?: ProcessingState; archive?: ArchiveState; animation?: boolean; flowTaps?: boolean; suspendOriginal?: boolean; prioritize?: boolean}>()
const emit = defineEmits<{size: [width: number, height: number]; zoom: []; bookmark: []}>()
const taps = new ImageTaps(() => emit('zoom'), () => emit('bookmark'))
const image = ref<HTMLImageElement | null>(null), failed = ref(false), revision = ref(0)
const originalLoaded = ref(false)
const suspended = computed(() => !!props.src && !!props.suspendOriginal && !originalLoaded.value && !failed.value)
const displaySrc = computed(() => activeOriginalSrc(props.src, props.suspendOriginal, originalLoaded.value))
watch(revision, () => { originalLoaded.value = false }, {flush: 'sync'})
const delayedPreview = useDelayedPreview(() => revision.value, () =>
  props.thumbnail || failed.value || originalLoaded.value || suspended.value ? null : readerPreview(props))
const underlaySrc = computed(() => (suspended.value ? readerPreview(props) : null) || delayedPreview.value)
function releaseImageElement(el: HTMLImageElement | null) {
  if (!el) return
  el.onload = null
  el.onerror = null
  el.src = ''
  el.removeAttribute('src')
}
watch(displaySrc, (next, prev) => {
  if (prev && !next) releaseImageElement(image.value)
}, {flush: 'sync'})
const placeholder = computed(() => mediaPlaceholder(props, props.state === 'failed' ? 'failed' : 'pending', props.animation))
watch(() => props.src, () => { taps.cancel(); failed.value = false; revision.value++ })
watch(() => props.state, (state, previous) => {
  if (state === 'verified' && previous && previous !== 'verified' && failed.value) {
    failed.value = false; revision.value++
  }
})
watch(() => props.recovery?.status, (status, previous) => {
  if (status === 'ready' && previous && previous !== 'ready' && failed.value) {
    failed.value = false; revision.value++
  }
})
let observation: ReturnType<typeof mediaObservation>
watch([displaySrc, revision, failed], () => {
  observation?.cancel('navigation')
  observation = displaySrc.value && !failed.value ? mediaObservation(displaySrc.value) : undefined
}, {immediate: true})
function loaded(event: Event) {
  if (!image.value || event.target !== image.value) return
  originalLoaded.value = true
  observation?.loaded(image.value); observation?.decoded('unsupported')
  emit('size', image.value.naturalWidth, image.value.naturalHeight)
}
function loadFailed(event: Event) {
  if (event.target !== image.value) return
  observation?.error()
  failed.value = true
}
onBeforeUnmount(() => { observation?.cancel('unmounted'); taps.cancel(); releaseImageElement(image.value) })
</script>
<template>
  <div class="media-image" :class="{'media-thumbnail': thumbnail}">
    <img v-if="displaySrc && !failed" class="media-original" :class="{'media-with-underlay': underlaySrc}" :key="revision" ref="image" :src="displaySrc" :alt="label" :width="width" :height="height" :loading="thumbnail ? 'lazy' : undefined" :fetchpriority="thumbnail ? 'low' : prioritize === true ? 'high' : prioritize === false ? 'low' : undefined" draggable="false" decoding="async"
      @load="loaded" @error="loadFailed" @dblclick.prevent="!flowTaps && emit('zoom')"
      @pointerdown="flowTaps && $event.button === 0 && taps.down($event.pointerId, $event.clientX, $event.clientY)"
      @pointermove="flowTaps && taps.move($event.pointerId, $event.clientX, $event.clientY)"
      @pointerup="flowTaps && taps.up($event.pointerId, $event.clientX, $event.clientY)"
      @pointercancel="taps.cancelPointer($event.pointerId)">
    <div v-else-if="!suspended || !underlaySrc" class="media-placeholder">
      <span>{{ suspended ? '原图准备中…' : src ? '这张图片暂时无法显示' : placeholder.label }}</span>
      <span v-if="!src && placeholder.reason" class="placeholder-reason">{{ placeholder.reason }}</span>
      <button v-if="src && failed && !thumbnail && !suspended" type="button" class="quiet" @click.stop="failed = false; revision++">重试图片</button>
    </div>
    <div v-if="underlaySrc" class="media-underlay" aria-hidden="true">
      <img :src="underlaySrc" alt="" fetchpriority="low" decoding="async" draggable="false">
      <span>原图加载中…</span>
    </div>
  </div>
</template>

<style scoped>
.media-image { position: relative; }
.media-with-underlay { opacity: 0; }
.media-underlay { position: absolute; inset: 0; overflow: hidden; pointer-events: none; animation: reveal-preview 140ms ease-out; }
.media-image .media-underlay img { width: 100%; height: 100%; object-fit: cover; filter: blur(12px); transform: scale(1.04); }
.media-underlay span { position: absolute; right: 8px; bottom: 8px; padding: 3px 7px; border-radius: 5px; background: #10151cbf; color: #fff; font-size: 11px; }
@keyframes reveal-preview { from { opacity: 0; } to { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .media-underlay { animation: none; } }
</style>
