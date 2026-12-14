<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api, write } from '../api'
import { dropIndex, moveArtist } from '../state/artistOrder'
import Icon from './Icon.vue'

interface Row {id: number; name: string; avatar: string | null; work_count: number}
const emit = defineEmits<{cancel: []; saved: []}>()
const rows = shallowRef<Row[]>([])
const list = ref<HTMLElement | null>(null)
const loading = ref(true), saving = ref(false), error = ref('')
const controller = new AbortController()
let version = ''
const dragging = ref(-1)
let pointer = -1, start = -1, clientY = 0, frame = 0

onMounted(async () => {
  try {
    const data = await api<{items: Row[]; order_version: string}>('/api/artists/order', {signal: controller.signal})
    version = data.order_version
    rows.value = data.items
  } catch (e) {
    if (!controller.signal.aborted) error.value = e instanceof Error ? e.message : '画师顺序读取失败'
  } finally { loading.value = false }
})
onBeforeUnmount(() => { controller.abort(); cancelAnimationFrame(frame) })

async function save() {
  if (!version || saving.value || dragging.value >= 0) return
  saving.value = true
  error.value = ''
  try {
    await write('/api/artists/order', {ids: rows.value.map(row => row.id), expected_version: version}, 'PUT')
    if (!controller.signal.aborted) emit('saved')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '顺序未能保存，请重试'
  } finally { saving.value = false }
}

async function move(from: number, to: number) {
  if (dragging.value >= 0 || saving.value) return
  rows.value = moveArtist(rows.value, from, to)
  await nextTick()
  const target = list.value?.children[to] as HTMLElement | undefined
  target?.focus({preventScroll: true})
  target?.scrollIntoView({block: 'nearest'})
}

function reorder() {
  const container = list.value!
  const first = container.firstElementChild!.getBoundingClientRect()
  const target = dropIndex(clientY, first.top, first.height, rows.value.length)
  rows.value = moveArtist(rows.value, dragging.value, target)
  dragging.value = target
}
function scrollEdge() {
  frame = 0
  const container = list.value
  if (!container || dragging.value < 0) return
  const {top, bottom} = container.getBoundingClientRect()
  const distance = Math.min(0, clientY - top - 44) + Math.max(0, clientY - bottom + 44)
  if (!distance) return
  const before = container.scrollTop
  container.scrollTop += Math.sign(distance) * Math.min(18, Math.ceil(Math.abs(distance) / 3))
  if (container.scrollTop !== before) {
    reorder()
    frame = requestAnimationFrame(scrollEdge)
  }
}
function down(event: PointerEvent, index: number) {
  if (!event.isPrimary || event.button !== 0 || pointer !== -1 || saving.value) return
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture(event.pointerId)
  pointer = event.pointerId
  start = dragging.value = index
}
function drag(event: PointerEvent) {
  if (event.pointerId !== pointer) return
  clientY = event.clientY
  reorder()
  if (!frame) frame = requestAnimationFrame(scrollEdge)
}
function finish(event: PointerEvent) {
  if (event.pointerId !== pointer) return
  cancelAnimationFrame(frame)
  frame = 0
  if (event.type !== 'pointerup') rows.value = moveArtist(rows.value, dragging.value, start)
  pointer = dragging.value = -1
}
</script>

<template>
  <section class="artist-order" aria-label="调整画师顺序">
    <div class="order-head">
      <h2>调整顺序</h2>
      <button :disabled="saving" @click="emit('cancel')">取消</button>
      <button class="primary" :disabled="loading || saving || !rows.length || dragging >= 0" @click="save">{{ saving ? '保存中…' : '保存顺序' }}</button>
    </div>
    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-if="loading" class="muted">正在读取画师…</p>
    <p v-else-if="!rows.length && !error" class="empty">还没有画师</p>
    <ol ref="list" class="order-list">
      <!-- Stable positions keep the captured handle mounted while the row contents move. -->
      <li v-for="(artist, index) in rows" :key="index" :class="{moving: dragging === index}" tabindex="-1">
        <span class="order-handle" aria-hidden="true" @pointerdown="down($event, index)" @pointermove="drag"
          @pointerup="finish" @pointercancel="finish" @lostpointercapture="finish">≡</span>
        <small>{{ index + 1 }}</small>
        <img v-if="artist.avatar" :src="artist.avatar" loading="lazy" alt="">
        <Icon v-else name="artists" />
        <span class="order-name" :title="artist.name">{{ artist.name }}</span>
        <small>{{ artist.work_count }} 件</small>
        <button :disabled="saving || !index" :aria-label="'置顶 ' + artist.name" @click="move(index, 0)">置顶</button>
        <button :disabled="saving || !index" :aria-label="'上移 ' + artist.name" @click="move(index, index - 1)">↑</button>
        <button :disabled="saving || index === rows.length - 1" :aria-label="'下移 ' + artist.name" @click="move(index, index + 1)">↓</button>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.artist-order{height:100%;display:flex;flex-direction:column;gap:14px}
.order-head,.order-list li{display:flex;align-items:center;gap:8px}
.order-head h2{margin-right:auto}
.order-list{list-style:none;margin:0;padding:0;overflow:auto;overscroll-behavior:contain;background:var(--surface);border:1px solid var(--line);border-radius:12px;overflow-anchor:none}
.order-list li{height:58px;border-bottom:1px solid var(--line);padding-right:10px;font-size:13px}
.order-list li.moving{background:var(--surface2);color:var(--accent);box-shadow:inset 3px 0 var(--accent)}
.order-handle{touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none;display:grid;place-items:center;width:42px;height:100%;font-size:22px;color:var(--muted)}
.order-handle:active{cursor:grabbing}
.order-list img,.order-list .icon{width:32px;height:32px;border-radius:50%;object-fit:cover}
.order-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.order-list button{min-width:38px;padding:4px 8px}
@media(max-width:540px){
  .order-list li{gap:4px;padding-right:4px}
  .order-list img,.order-list .icon{width:24px;height:24px}
  .order-handle,.order-list button{width:34px;min-width:34px;padding:0}
}
</style>
