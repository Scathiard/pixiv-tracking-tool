<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  computeVirtualPage,
  GALLERY_RAIL_PAGE_SIZE,
  pointerRatioToPage,
} from '../state/galleryPageRail'

const props = defineProps<{
  anchorIndex: number
  total: number
  totalExact: boolean
  loading?: boolean
  scrolling?: boolean
  pageSize?: number
}>()

const emit = defineEmits<{
  jump: [page: number]
}>()

const rootRef = ref<HTMLElement | null>(null)
const trackRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)

const dragging = ref(false)
const hovering = ref(false)
const jumpOpen = ref(false)
const awake = ref(true)
const dragPage = ref(1)
const inputPage = ref(1)

let activePointerId: number | null = null
let fadeTimer = 0

const effectivePageSize = computed(() => props.pageSize || GALLERY_RAIL_PAGE_SIZE)
const pageState = computed(() =>
  computeVirtualPage(props.anchorIndex, props.total, effectivePageSize.value),
)
const displayPage = computed(() => (dragging.value ? dragPage.value : pageState.value.current))
const percent = computed(() => {
  if (pageState.value.totalPages <= 1) return 0
  return ((displayPage.value - 1) / (pageState.value.totalPages - 1)) * 100
})

function bumpAwake() {
  awake.value = true
  clearTimeout(fadeTimer)
  if (dragging.value || hovering.value || jumpOpen.value) return
  fadeTimer = window.setTimeout(() => {
    fadeTimer = 0
    if (!dragging.value && !hovering.value && !jumpOpen.value) {
      awake.value = false
    }
  }, 1500)
}

function pageFromClientY(clientY: number): number {
  const track = trackRef.value
  if (!track) return pageState.value.current
  const rect = track.getBoundingClientRect()
  const ratio = rect.height > 0 ? (clientY - rect.top) / rect.height : 0
  return pointerRatioToPage(ratio, pageState.value.totalPages)
}

function releasePointer() {
  if (activePointerId !== null && trackRef.value?.hasPointerCapture?.(activePointerId)) {
    trackRef.value.releasePointerCapture(activePointerId)
  }
  activePointerId = null
}

function onTrackPointerDown(event: PointerEvent) {
  if (props.loading || pageState.value.totalPages <= 1 || !event.isPrimary) return
  if (event.pointerType === 'mouse' && event.button !== 0) return
  event.preventDefault()
  event.stopPropagation()
  jumpOpen.value = false
  activePointerId = event.pointerId
  trackRef.value?.setPointerCapture?.(event.pointerId)
  dragging.value = true
  dragPage.value = pageFromClientY(event.clientY)
  bumpAwake()
}

function onTrackPointerMove(event: PointerEvent) {
  if (!dragging.value || activePointerId !== event.pointerId) return
  if (event.cancelable) event.preventDefault()
  event.stopPropagation()
  dragPage.value = pageFromClientY(event.clientY)
}

function onTrackPointerEnd(event: PointerEvent) {
  if (!dragging.value || activePointerId !== event.pointerId) return
  event.stopPropagation()
  const cancelled = event.type === 'pointercancel'
  const target = pageFromClientY(event.clientY)
  releasePointer()
  dragging.value = false
  bumpAwake()
  if (!cancelled && !props.loading) {
    emit('jump', target)
  }
}

async function togglePopover() {
  if (props.loading) return
  jumpOpen.value = !jumpOpen.value
  if (jumpOpen.value) {
    inputPage.value = pageState.value.current
    bumpAwake()
    await nextTick()
    inputRef.value?.focus()
    inputRef.value?.select()
  } else {
    bumpAwake()
  }
}

function submitJump(target = inputPage.value) {
  if (props.loading || !Number.isFinite(target)) return
  const clamped = Math.max(1, Math.min(pageState.value.totalPages, Math.round(target)))
  jumpOpen.value = false
  bumpAwake()
  emit('jump', clamped)
}

function onDocumentPointerDown(event: PointerEvent) {
  if (!jumpOpen.value) return
  if (rootRef.value && event.target instanceof Node && !rootRef.value.contains(event.target)) {
    jumpOpen.value = false
    bumpAwake()
  }
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && jumpOpen.value) {
    event.preventDefault()
    jumpOpen.value = false
    bumpAwake()
  }
}

watch([() => props.anchorIndex, () => props.scrolling], () => {
  bumpAwake()
}, { immediate: true })

watch(jumpOpen, open => {
  if (open) document.addEventListener('pointerdown', onDocumentPointerDown, true)
  else document.removeEventListener('pointerdown', onDocumentPointerDown, true)
})

onBeforeUnmount(() => {
  clearTimeout(fadeTimer)
  releasePointer()
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
})
</script>

<template>
  <aside
    ref="rootRef"
    class="gallery-page-rail"
    :class="{ awake, dragging, open: jumpOpen }"
    aria-label="无限滚动页码导航"
    @mouseenter="hovering = true; bumpAwake()"
    @mouseleave="hovering = false; bumpAwake()"
    @keydown="onKeyDown"
  >
    <button
      type="button"
      class="rail-capsule"
      :disabled="loading"
      :aria-expanded="jumpOpen"
      :title="`第 ${displayPage} / ${pageState.totalPages} 页 · 点击快速跳页`"
      @click="togglePopover"
    >
      {{ displayPage }}/{{ pageState.totalPages }}{{ totalExact ? '' : '+' }}
    </button>

    <div
      ref="trackRef"
      class="rail-track"
      role="slider"
      tabindex="0"
      aria-orientation="vertical"
      aria-label="拖动跳转图库页码"
      :aria-valuemin="1"
      :aria-valuemax="pageState.totalPages"
      :aria-valuenow="displayPage"
      @pointerdown="onTrackPointerDown"
      @pointermove="onTrackPointerMove"
      @pointerup="onTrackPointerEnd"
      @pointercancel="onTrackPointerEnd"
      @lostpointercapture="onTrackPointerEnd"
    >
      <div class="rail-bar">
        <div class="rail-fill" :style="{ height: `${percent}%` }" />
        <div class="rail-thumb" :style="{ top: `${percent}%` }" />
      </div>
      <div v-if="dragging" class="rail-bubble" :style="{ top: `${percent}%` }">
        第 {{ dragPage }} / {{ pageState.totalPages }} 页
      </div>
    </div>

    <form v-if="jumpOpen" class="rail-popover" @submit.prevent="submitJump()">
      <label class="rail-input-row">
        <span>跳到第</span>
        <input
          ref="inputRef"
          v-model.number="inputPage"
          type="number"
          min="1"
          :max="pageState.totalPages"
          aria-label="输入目标页码"
        >
        <span>页</span>
      </label>
      <div class="rail-popover-actions">
        <button type="button" @click="submitJump(1)">首页</button>
        <button type="button" @click="submitJump(pageState.totalPages)">末页</button>
        <button type="submit" class="primary">跳转</button>
      </div>
    </form>
  </aside>
</template>

<style scoped>
.gallery-page-rail {
  position: absolute;
  right: 10px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 6;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 8px;
  opacity: 0.36;
  transition: opacity 0.22s ease;
}

.gallery-page-rail.awake,
.gallery-page-rail.dragging,
.gallery-page-rail.open {
  opacity: 1;
}

.rail-capsule {
  min-height: 28px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--text);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  box-shadow: 0 4px 14px var(--shadow);
  white-space: nowrap;
}

.rail-track {
  position: relative;
  width: 28px;
  height: 168px;
  display: flex;
  justify-content: center;
  padding: 8px 0;
  touch-action: none;
  user-select: none;
  cursor: pointer;
}

.rail-bar {
  position: relative;
  width: 4px;
  height: 100%;
  border-radius: 999px;
  background: var(--surface2);
  border: 1px solid var(--line);
}

.rail-fill {
  width: 100%;
  border-radius: 999px;
  background: var(--accent);
}

.rail-thumb {
  position: absolute;
  left: 50%;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid var(--surface);
  box-shadow: 0 1px 5px #0004;
  transform: translate(-50%, -50%);
  transition: transform 0.1s ease;
}

.dragging .rail-thumb {
  transform: translate(-50%, -50%) scale(1.28);
}

.rail-bubble {
  position: absolute;
  right: calc(100% + 8px);
  transform: translateY(-50%);
  padding: 4px 9px;
  border-radius: 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  box-shadow: 0 6px 18px var(--shadow);
  color: var(--text);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  pointer-events: none;
}

.rail-popover {
  position: absolute;
  right: calc(100% + 10px);
  top: 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  box-shadow: 0 10px 28px var(--shadow);
  display: grid;
  gap: 8px;
  min-width: 176px;
}

.rail-input-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}

.rail-input-row input {
  width: 68px;
  min-height: 32px;
  padding: 4px 6px;
  text-align: center;
}

.rail-popover-actions {
  display: flex;
  gap: 6px;
  justify-content: flex-end;
}

.rail-popover-actions button {
  min-height: 30px;
  padding: 4px 8px;
  font-size: 11px;
}

@media (max-width: 760px) {
  .gallery-page-rail {
    right: 6px;
  }
  .rail-track {
    height: 140px;
  }
}
</style>
