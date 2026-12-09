<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import {
  commitStarPickerSelection,
  getStarPickerOptions,
  resolveStarPickerPointer,
  type StarPickerValue,
} from '../state/starPicker'

const props = defineProps<{ rating: number; busy?: boolean }>()
const emit = defineEmits<{ change: [rating: number] }>()

const rootRef = ref<HTMLElement | null>(null)
const triggerRef = ref<HTMLButtonElement | null>(null)
const columnRef = ref<HTMLElement | null>(null)

const opened = ref(false)
const touchDragging = ref(false)
const dragPreview = ref<StarPickerValue | null>(null)
const hoverPreview = ref<StarPickerValue | null>(null)

let activePointerId: number | null = null
let ignoreClickUntil = 0

const options = computed(() => getStarPickerOptions(props.rating))
const activePreview = computed<StarPickerValue | null>(() =>
  touchDragging.value ? dragPreview.value : hoverPreview.value,
)
const displayedLit = computed(() => {
  if (activePreview.value !== null) return activePreview.value
  return props.rating
})
const hintText = computed(() => {
  if (activePreview.value === 0) return '清除评分'
  if (activePreview.value !== null) return `${activePreview.value} 星`
  return props.rating > 0 ? '滑动改分或清除' : '向上滑动评分'
})

function readColumnAndSlots() {
  const column = columnRef.value
  if (!column) return null
  const buttons = [...column.querySelectorAll<HTMLElement>('[data-star-value]')]
  const slots = buttons
    .map(el => ({
      value: Number(el.dataset.starValue) as StarPickerValue,
      rect: el.getBoundingClientRect(),
    }))
  return { menuRect: column.getBoundingClientRect(), slots }
}

function resolveAt(clientX: number, clientY: number): StarPickerValue | null {
  const measured = readColumnAndSlots()
  if (!measured) return null
  return resolveStarPickerPointer({ x: clientX, y: clientY }, measured.menuRect, measured.slots)
}

function resetTouchState() {
  if (activePointerId !== null && triggerRef.value?.hasPointerCapture?.(activePointerId)) {
    triggerRef.value.releasePointerCapture(activePointerId)
  }
  activePointerId = null
  touchDragging.value = false
  dragPreview.value = null
  opened.value = false
}

function onMouseEnter() {
  if (props.busy || touchDragging.value) return
  opened.value = true
}

function onMouseLeave() {
  if (touchDragging.value) return
  hoverPreview.value = null
  opened.value = false
}

function onFocusOut(event: FocusEvent) {
  if (touchDragging.value) return
  const next = event.relatedTarget as Node | null
  if (next && rootRef.value?.contains(next)) return
  hoverPreview.value = null
  opened.value = false
}

function onTriggerClick(event: MouseEvent) {
  if (props.busy || touchDragging.value || performance.now() < ignoreClickUntil) {
    event.preventDefault()
    return
  }
  // Keyboard activation (detail === 0) toggles the menu; pointer clicks rely on hover/drag.
  if (event.detail === 0) {
    opened.value = !opened.value
  }
}

async function onPointerDown(event: PointerEvent) {
  if (props.busy || event.pointerType === 'mouse' || !event.isPrimary) return
  event.preventDefault()
  event.stopPropagation()
  activePointerId = event.pointerId
  touchDragging.value = true
  dragPreview.value = null
  hoverPreview.value = null
  opened.value = true
  triggerRef.value?.setPointerCapture?.(event.pointerId)
  await nextTick()
  if (touchDragging.value && activePointerId === event.pointerId) {
    dragPreview.value = resolveAt(event.clientX, event.clientY)
  }
}

function onPointerMove(event: PointerEvent) {
  if (!touchDragging.value || activePointerId !== event.pointerId) return
  if (event.cancelable) event.preventDefault()
  event.stopPropagation()
  dragPreview.value = resolveAt(event.clientX, event.clientY)
}

function finishTouch(event: PointerEvent, commit: boolean) {
  if (!touchDragging.value || activePointerId !== event.pointerId) return
  event.stopPropagation()
  ignoreClickUntil = performance.now() + 400
  const selected = commit ? (resolveAt(event.clientX, event.clientY) ?? dragPreview.value) : null
  resetTouchState()
  if (!commit || props.busy) return
  const nextRating = commitStarPickerSelection(props.rating, selected, 'drag')
  if (nextRating !== null) emit('change', nextRating)
}

function selectByClick(value: StarPickerValue) {
  if (props.busy) return
  const nextRating = commitStarPickerSelection(props.rating, value, 'click')
  hoverPreview.value = null
  opened.value = false
  if (nextRating !== null) emit('change', nextRating)
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && opened.value) {
    event.preventDefault()
    event.stopPropagation()
    hoverPreview.value = null
    opened.value = false
    triggerRef.value?.focus({ preventScroll: true })
  }
}

onBeforeUnmount(() => {
  resetTouchState()
})
</script>

<template>
  <div
    ref="rootRef"
    class="star-rating"
    data-no-navigation
    :aria-busy="busy || undefined"
    @mouseenter="onMouseEnter"
    @mouseleave="onMouseLeave"
    @focusout="onFocusOut"
    @keydown="onKeyDown"
  >
    <button
      ref="triggerRef"
      type="button"
      class="star-trigger"
      :class="{ rated: rating > 0, open: opened }"
      :disabled="busy"
      :aria-label="rating > 0 ? `本地评分：${rating} 星，按住上滑或悬停修改` : '本地评分，按住上滑或悬停打分'"
      :title="rating > 0 ? `当前 ${rating} 星` : '评分'"
      aria-haspopup="listbox"
      :aria-expanded="opened"
      @click="onTriggerClick"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="finishTouch($event, true)"
      @pointercancel="finishTouch($event, false)"
      @lostpointercapture="finishTouch($event, false)"
    >
      <span class="star-glyph" aria-hidden="true">{{ rating > 0 ? '★' : '☆' }}</span>
      <span v-if="rating > 0" class="star-badge">{{ rating }}</span>
    </button>

    <div v-if="opened" class="star-popup" role="listbox" aria-label="选择星级评分">
      <div v-if="touchDragging" class="star-hint" aria-live="polite">{{ hintText }}</div>
      <div ref="columnRef" class="star-column">
        <button
          v-for="opt in options"
          :key="opt"
          type="button"
          class="star-option"
          role="option"
          :data-star-value="opt"
          :aria-selected="opt > 0 && rating === opt"
          :aria-label="opt === 0 ? '清除评分' : `评为 ${opt} 星`"
          :class="{
            clear: opt === 0,
            targeted: activePreview === opt,
            lit: opt > 0 && displayedLit >= opt,
            current: opt > 0 && rating === opt,
          }"
          @mouseenter="hoverPreview = opt"
          @mouseleave="hoverPreview = null"
          @click.stop="selectByClick(opt)"
        >
          <span v-if="opt === 0" class="clear-glyph" aria-hidden="true">×</span>
          <template v-else>
            <span class="opt-glyph" aria-hidden="true">{{ displayedLit >= opt ? '★' : '☆' }}</span>
            <small class="opt-num">{{ opt }}</small>
          </template>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.star-rating {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
}

.star-trigger {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  min-height: 44px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  touch-action: none;
  user-select: none;
}

.star-trigger.rated {
  color: #d49622;
}

.star-trigger.open,
.star-trigger:active:not(:disabled) {
  background: var(--surface2);
}

@media (hover: hover) {
  .star-trigger:hover:not(:disabled) {
    background: var(--surface2);
  }
}

.star-glyph {
  font-size: 20px;
  line-height: 1;
}

.star-badge {
  position: absolute;
  right: 4px;
  bottom: 5px;
  min-width: 13px;
  height: 13px;
  padding: 0 2px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: #d49622;
  font-size: 9px;
  font-weight: 700;
  line-height: 11px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.star-popup {
  position: absolute;
  bottom: 100%;
  left: 50%;
  transform: translateX(-50%);
  z-index: 40;
  padding-bottom: 6px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.star-hint {
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
  box-shadow: 0 4px 14px var(--shadow);
  color: var(--text);
  font-size: 11px;
  white-space: nowrap;
  pointer-events: none;
}

.star-column {
  display: flex;
  flex-direction: column;
  padding: 4px;
  border-radius: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  box-shadow: 0 10px 28px var(--shadow);
}

.star-option {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  width: 44px;
  height: 36px;
  min-height: 36px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 16px;
  line-height: 1;
  user-select: none;
}

.star-option.lit {
  color: #d49622;
}

.star-option.targeted {
  background: var(--surface2);
  transform: scale(1.06);
}

.star-option.clear {
  margin-top: 2px;
  border-top: 1px solid var(--line);
  border-radius: 0 0 6px 6px;
  color: var(--muted);
}

.star-option.clear.targeted,
.star-option.clear:hover {
  background: color-mix(in srgb, var(--danger) 14%, transparent);
  color: var(--danger);
}

.clear-glyph {
  font-size: 18px;
  font-weight: 600;
  line-height: 1;
}

.opt-num {
  font-size: 10px;
  font-weight: 600;
  opacity: 0.75;
  font-variant-numeric: tabular-nums;
}
</style>
