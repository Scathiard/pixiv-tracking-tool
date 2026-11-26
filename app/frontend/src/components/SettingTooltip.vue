<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'

defineProps<{label: string; text: string}>()
const id = useId()
const button = ref<HTMLButtonElement | null>(null)
const bubble = ref<HTMLSpanElement | null>(null)
const visible = ref(false)
const position = ref({left: '12px', top: '12px'})
let pinned = false

function hide() { pinned = false; visible.value = false }
function toggle() {
  if (pinned) hide()
  else { pinned = true; visible.value = true }
}
function hover(event: PointerEvent) {
  if (event.pointerType === 'mouse') visible.value = true
}
function leave() {
  if (!pinned && !button.value?.matches(':focus-visible')) hide()
}
function focus() {
  if (button.value?.matches(':focus-visible')) visible.value = true
}
function blur() { if (!pinned) hide() }
function place() {
  if (!button.value || !bubble.value) return
  const anchor = button.value.getBoundingClientRect()
  const {width, height} = bubble.value.getBoundingClientRect()
  const view = document.documentElement
  const left = Math.max(12, Math.min(anchor.left, view.clientWidth - width - 12))
  const top = anchor.bottom + 6 + height <= view.clientHeight - 12
    ? anchor.bottom + 6 : Math.max(12, anchor.top - height - 6)
  position.value = {left: left + 'px', top: top + 'px'}
}
function outside(event: PointerEvent) {
  if (event.target instanceof Node && !button.value?.contains(event.target)) hide()
}
function escape(event: KeyboardEvent) { if (event.key === 'Escape') hide() }
function removeListeners() {
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('keydown', escape)
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', place, true)
}
watch(visible, open => {
  if (!open) { removeListeners(); return }
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('keydown', escape)
  window.addEventListener('resize', place)
  window.addEventListener('scroll', place, true)
  void nextTick(place)
})
onBeforeUnmount(removeListeners)
</script>

<template>
  <button ref="button" type="button" class="setting-help" :aria-label="'关于' + label"
    :aria-expanded="visible" :aria-describedby="visible ? id : undefined"
    @pointerenter="hover" @pointerleave="leave" @focus="focus" @blur="blur" @click="toggle">?</button>
  <Teleport to="body">
    <span v-if="visible" :id="id" ref="bubble" class="setting-help-bubble" role="tooltip" :style="position">{{ text }}</span>
  </Teleport>
</template>

<style scoped>
.setting-help {
  display: inline-grid; place-items: center; flex: none; width: 22px; height: 22px; min-height: 0;
  padding: 0; border: 1px solid var(--line); border-radius: 50%;
  background: var(--surface2); color: var(--muted); font-size: 12px; font-weight: 600;
}
.setting-help-bubble {
  position: fixed; z-index: 25; width: min(264px, calc(100vw - 24px)); padding: 9px 12px;
  pointer-events: none; border: 1px solid var(--line); border-radius: 8px;
  background: var(--surface); color: var(--text); box-shadow: 0 4px 16px var(--shadow);
  font-size: 12px; line-height: 1.55; overflow-wrap: anywhere; font-weight: 400;
}
@media (pointer: coarse) { .setting-help { width: 28px; height: 28px; } }
</style>
