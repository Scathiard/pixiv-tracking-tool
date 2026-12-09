<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { fractionToStep, stepToFraction } from '../state/scrubber'
import Icon from './Icon.vue'

const props = defineProps<{
  value: number
  total: number
  playable?: boolean
  playing?: boolean
  disabled?: boolean
  label?: string
  formatBadge?: (value: number, total: number) => string
  formatBubble?: (value: number, total: number) => string
}>()

const emit = defineEmits<{
  scrubStart: [index: number]
  scrub: [index: number]
  scrubEnd: [index: number]
  togglePlay: []
}>()

const trackHitRef = ref<HTMLElement | null>(null)
const railRef = ref<HTMLElement | null>(null)
const dragging = ref(false)
const dragIndex = ref(0)
let activePointerId: number | null = null

const safeTotal = computed(() => Math.max(1, props.total))
const clampedValue = computed(() => Math.max(0, Math.min(safeTotal.value - 1, Math.round(props.value))))
const displayIndex = computed(() => (dragging.value ? dragIndex.value : clampedValue.value))
const percent = computed(() => stepToFraction(displayIndex.value, safeTotal.value) * 100)

const badgeText = computed(() =>
  props.formatBadge
    ? props.formatBadge(displayIndex.value, safeTotal.value)
    : `${displayIndex.value + 1}/${safeTotal.value}`,
)
const bubbleText = computed(() =>
  props.formatBubble
    ? props.formatBubble(displayIndex.value, safeTotal.value)
    : `第 ${displayIndex.value + 1} / ${safeTotal.value} 页`,
)

function stepFromClientX(clientX: number): number {
  const rail = railRef.value ?? trackHitRef.value
  if (!rail) return clampedValue.value
  const rect = rail.getBoundingClientRect()
  const fraction = rect.width > 0 ? (clientX - rect.left) / rect.width : 0
  return fractionToStep(fraction, safeTotal.value)
}

function releasePointer() {
  if (activePointerId !== null && trackHitRef.value?.hasPointerCapture?.(activePointerId)) {
    trackHitRef.value.releasePointerCapture(activePointerId)
  }
  activePointerId = null
}

function onPointerDown(event: PointerEvent) {
  if (props.disabled || safeTotal.value <= 1 || !event.isPrimary) return
  if (event.pointerType === 'mouse' && event.button !== 0) return
  event.preventDefault()
  event.stopPropagation()
  activePointerId = event.pointerId
  trackHitRef.value?.setPointerCapture?.(event.pointerId)
  const target = stepFromClientX(event.clientX)
  dragging.value = true
  dragIndex.value = target
  emit('scrubStart', target)
  emit('scrub', target)
}

function onPointerMove(event: PointerEvent) {
  if (!dragging.value || activePointerId !== event.pointerId) return
  if (event.cancelable) event.preventDefault()
  event.stopPropagation()
  const target = stepFromClientX(event.clientX)
  if (target !== dragIndex.value) {
    dragIndex.value = target
    emit('scrub', target)
  }
}

function onPointerEnd(event: PointerEvent) {
  if (!dragging.value || activePointerId !== event.pointerId) return
  event.stopPropagation()
  const target = stepFromClientX(event.clientX)
  if (target !== dragIndex.value) {
    dragIndex.value = target
    emit('scrub', target)
  }
  releasePointer()
  dragging.value = false
  emit('scrubEnd', dragIndex.value)
}

function onKeyDown(event: KeyboardEvent) {
  if (props.disabled || safeTotal.value <= 1) return
  let next: number | null = null
  if (event.key === 'ArrowLeft') next = Math.max(0, clampedValue.value - 1)
  else if (event.key === 'ArrowRight') next = Math.min(safeTotal.value - 1, clampedValue.value + 1)
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = safeTotal.value - 1
  else if ((event.key === ' ' || event.code === 'Space') && props.playable) {
    event.preventDefault()
    event.stopPropagation()
    emit('togglePlay')
    return
  }
  if (next === null) return
  event.preventDefault()
  event.stopPropagation()
  emit('scrub', next)
  emit('scrubEnd', next)
}

onBeforeUnmount(() => {
  releasePointer()
})
</script>

<template>
  <div class="media-scrubber" :class="{ dragging }" data-no-navigation>
    <button
      v-if="playable"
      type="button"
      class="scrubber-play"
      :disabled="disabled"
      :aria-label="playing ? '暂停播放' : '继续播放'"
      :title="playing ? '暂停' : '播放'"
      @click.stop="emit('togglePlay')"
    >
      <Icon :name="playing ? 'pause' : 'play'" />
    </button>

    <div
      ref="trackHitRef"
      class="scrubber-track-hit"
      role="slider"
      :tabindex="disabled ? -1 : 0"
      :aria-label="label || '进度条'"
      :aria-valuemin="1"
      :aria-valuemax="safeTotal"
      :aria-valuenow="displayIndex + 1"
      :aria-valuetext="bubbleText"
      :aria-disabled="disabled || undefined"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerEnd"
      @pointercancel="onPointerEnd"
      @lostpointercapture="onPointerEnd"
      @keydown="onKeyDown"
    >
      <div v-if="dragging" class="scrubber-bubble" :style="{ left: `${percent}%`, transform: `translateX(-${percent}%)` }">
        {{ bubbleText }}
      </div>
      <div ref="railRef" class="scrubber-rail">
        <div class="scrubber-fill" :style="{ width: `${percent}%` }" />
        <div class="scrubber-thumb" :style="{ left: `${percent}%` }" />
      </div>
    </div>

    <span class="scrubber-badge">{{ badgeText }}</span>
  </div>
</template>

<style scoped>
.media-scrubber {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  height: 44px;
}

.scrubber-play {
  flex: none;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  min-height: 34px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text);
}

.scrubber-play:active:not(:disabled) {
  background: var(--surface2);
}

@media (hover: hover) {
  .scrubber-play:hover:not(:disabled) {
    background: var(--surface2);
  }
}

.scrubber-play :deep(.icon) {
  width: 16px;
  height: 16px;
}

.scrubber-track-hit {
  position: relative;
  flex: 1;
  min-width: 48px;
  height: 44px;
  display: flex;
  align-items: center;
  touch-action: none;
  user-select: none;
  cursor: pointer;
}

.scrubber-track-hit:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
  border-radius: 4px;
}

.scrubber-rail {
  position: relative;
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: var(--surface2);
}

.dragging .scrubber-rail {
  height: 5px;
}

.scrubber-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
}

.scrubber-thumb {
  position: absolute;
  top: 50%;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: var(--accent);
  border: 2px solid var(--surface);
  box-shadow: 0 1px 4px #0004;
  transform: translate(-50%, -50%);
  transition: transform 0.1s ease;
}

.dragging .scrubber-thumb {
  transform: translate(-50%, -50%) scale(1.25);
}

.scrubber-bubble {
  position: absolute;
  bottom: calc(100% - 2px);
  padding: 4px 8px;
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
  z-index: 35;
}

.scrubber-badge {
  flex: none;
  font-size: 11px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
</style>
