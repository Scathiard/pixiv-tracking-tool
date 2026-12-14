<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import MediaImage from '../MediaImage.vue'
import Icon from './Icon.vue'
import {
  syncActiveUgoira,
  unregisterActiveUgoira,
  updateActiveUgoira,
} from '../state/activeUgoira'
import { streamControlsLockedKey } from '../state/streamReader'
import { advanceUgoiraClock, createUgoiraScrubSession } from '../state/ugoiraPlayback'
import { extractZipEntries, mimeForFrame } from '../state/ugoiraZip'
import type { PageData } from '../types'

interface UgoiraManifest {
  work_id: number
  revision_id: string | null
  mode: 'zip' | 'gif_only'
  zip_url: string | null
  gif_url: string | null
  frames: Array<{ file: string; delay: number }>
  width: number | null
  height: number | null
}

const props = defineProps<{
  page: PageData
  inactive?: boolean
  suspendOriginal?: boolean
  prioritize?: boolean
}>()

const emit = defineEmits<{
  size: [width: number, height: number]
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
const ready = ref(false)
const playing = ref(true)
const currentFrame = ref(0)
const frameCount = ref(0)
const pageHidden = ref(typeof document !== 'undefined' ? document.hidden : false)

const token = Symbol('ugoira')
const scrubSession = createUgoiraScrubSession(true)

let bitmaps: ImageBitmap[] = []
let delays: number[] = []
let clock = { frame: 0, carryMs: 0 }
let rafId = 0
let lastTick = 0
let loadAbort: AbortController | null = null
let tapTimer = 0
let tapStart: { id: number; x: number; y: number; at: number } | null = null

const streamLocked = inject(streamControlsLockedKey, null)
const isForeground = computed(() => !streamLocked?.value && !props.inactive && !props.suspendOriginal && !pageHidden.value)

function stopLoop() {
  if (rafId) {
    cancelAnimationFrame(rafId)
    rafId = 0
  }
  lastTick = 0
}

function drawFrame(index: number) {
  const canvas = canvasRef.value
  const bitmap = bitmaps[index]
  if (!canvas || !bitmap) return
  if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
    canvas.width = bitmap.width
    canvas.height = bitmap.height
  }
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  ctx.drawImage(bitmap, 0, 0)
}

function syncLoop() {
  stopLoop()
  if (!ready.value || frameCount.value <= 1 || !isForeground.value || !playing.value) return
  const step = (now: number) => {
    if (!ready.value || !isForeground.value || !playing.value) {
      rafId = 0
      return
    }
    const dt = lastTick ? now - lastTick : 0
    lastTick = now
    const next = advanceUgoiraClock(clock, dt, delays)
    clock = next
    if (next.frame !== currentFrame.value) {
      currentFrame.value = next.frame
      drawFrame(next.frame)
      updateActiveUgoira(token, { frame: next.frame })
    }
    rafId = requestAnimationFrame(step)
  }
  rafId = requestAnimationFrame(step)
}

function setFrame(index: number) {
  if (!bitmaps.length) return
  const clamped = Math.max(0, Math.min(bitmaps.length - 1, Math.round(index)))
  clock = { frame: clamped, carryMs: 0 }
  if (currentFrame.value !== clamped) {
    currentFrame.value = clamped
  }
  drawFrame(clamped)
  updateActiveUgoira(token, { frame: clamped })
}

function togglePlay() {
  if (!isForeground.value || !ready.value || frameCount.value <= 1) return
  const next = scrubSession.togglePlay()
  playing.value = next
  updateActiveUgoira(token, { playing: next })
  syncLoop()
}

function beginScrub(frame: number) {
  if (!ready.value || frameCount.value <= 1) return
  scrubSession.beginScrub()
  playing.value = scrubSession.playing
  updateActiveUgoira(token, { playing: playing.value })
  stopLoop()
  setFrame(frame)
}

function scrubTo(frame: number) {
  if (!ready.value || frameCount.value <= 1) return
  setFrame(frame)
}

function endScrub(frame: number) {
  if (!ready.value || frameCount.value <= 1) return
  setFrame(frame)
  const resumed = scrubSession.endScrub()
  playing.value = resumed
  updateActiveUgoira(token, { playing: resumed })
  syncLoop()
}

function syncRegistration() {
  syncActiveUgoira({
    token,
    workId: props.page.work_id,
    revisionId: props.page.revision_id ?? null,
    ready: ready.value,
    playing: playing.value,
    frame: currentFrame.value,
    frameCount: frameCount.value,
    togglePlay,
    beginScrub,
    scrubTo,
    endScrub,
  }, { suspendOriginal: props.suspendOriginal, inactive: props.inactive, streamLocked: streamLocked?.value })
}

function disposeBitmaps() {
  stopLoop()
  ready.value = false
  for (const bmp of bitmaps) {
    bmp.close?.()
  }
  bitmaps = []
  delays = []
  clock = { frame: 0, carryMs: 0 }
  currentFrame.value = 0
  frameCount.value = 0
  unregisterActiveUgoira(token)
}

async function loadUgoira() {
  loadAbort?.abort()
  disposeBitmaps()
  scrubSession.setPlaying(true)
  playing.value = true

  if (props.suspendOriginal || props.page.type !== 'ugoira') return

  const controller = (loadAbort = new AbortController())
  const workId = props.page.work_id
  const revisionId = props.page.revision_id
  const manifestPath = `/api/works/${workId}/ugoira${
    revisionId ? `?revision_id=${encodeURIComponent(revisionId)}` : ''
  }`

  try {
    const manifest = await api<UgoiraManifest>(manifestPath, {
      signal: controller.signal,
      priority: props.prioritize ? 'high' : 'low',
    })
    if (controller.signal.aborted) return
    if (manifest.mode !== 'zip' || !manifest.zip_url || !manifest.frames.length) return

    const response = await fetch(manifest.zip_url, { signal: controller.signal })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const archiveBuffer = await response.arrayBuffer()
    if (controller.signal.aborted) return

    const entries = await extractZipEntries(archiveBuffer)
    if (controller.signal.aborted) return

    const decoded: ImageBitmap[] = []
    const frameDelays: number[] = []
    try {
      for (const frame of manifest.frames) {
        const bytes = entries.get(frame.file)
        if (!bytes) throw new Error(`Missing ugoira frame ${frame.file}`)
        const copy = new Uint8Array(bytes.byteLength)
        copy.set(bytes)
        const bitmap = await createImageBitmap(new Blob([copy.buffer], { type: mimeForFrame(frame.file) }))
        if (controller.signal.aborted) {
          bitmap.close?.()
          throw new DOMException('Aborted', 'AbortError')
        }
        decoded.push(bitmap)
        frameDelays.push(Math.max(16, frame.delay || 80))
      }
    } catch (failure) {
      for (const bmp of decoded) bmp.close?.()
      throw failure
    }

    if (controller.signal.aborted || !decoded.length) {
      for (const bmp of decoded) bmp.close?.()
      return
    }

    bitmaps = decoded
    delays = frameDelays
    frameCount.value = decoded.length
    clock = { frame: 0, carryMs: 0 }
    currentFrame.value = 0
    ready.value = true
    drawFrame(0)
    emit('size', decoded[0]!.width, decoded[0]!.height)
    syncRegistration()
    syncLoop()
  } catch {
    // Keep underlying MediaImage GIF fallback visible if ZIP loading or decode fails.
  }
}

function onCanvasPointerDown(event: PointerEvent) {
  if (!ready.value || frameCount.value <= 1 || props.inactive) return
  if (!event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0)) return
  tapStart = { id: event.pointerId, x: event.clientX, y: event.clientY, at: performance.now() }
}

function onCanvasPointerUp(event: PointerEvent) {
  if (!tapStart || tapStart.id !== event.pointerId) return
  const moved = Math.hypot(event.clientX - tapStart.x, event.clientY - tapStart.y)
  const elapsed = performance.now() - tapStart.at
  tapStart = null
  if (moved > 8 || elapsed > 360) return
  if (tapTimer) {
    clearTimeout(tapTimer)
    tapTimer = 0
    return
  }
  tapTimer = window.setTimeout(() => {
    tapTimer = 0
    togglePlay()
  }, 240)
}

function onCanvasDoubleClick() {
  if (tapTimer) {
    clearTimeout(tapTimer)
    tapTimer = 0
  }
}

function onVisibilityChange() {
  pageHidden.value = document.hidden
}

watch(
  [() => props.page.work_id, () => props.page.revision_id, () => props.suspendOriginal],
  ([workId, revId, suspended], prev) => {
    const [prevWorkId, prevRevId, prevSuspended] = prev || []
    if (ready.value && !suspended && prevSuspended && workId === prevWorkId && revId === prevRevId) {
      syncRegistration()
      syncLoop()
      return
    }
    void loadUgoira()
  },
  { immediate: true },
)

watch(isForeground, () => {
  syncRegistration()
  syncLoop()
})

onMounted(() => {
  document.addEventListener('visibilitychange', onVisibilityChange)
  if (ready.value) {
    drawFrame(currentFrame.value)
    syncRegistration()
    syncLoop()
  }
})

onBeforeUnmount(() => {
  clearTimeout(tapTimer)
  loadAbort?.abort()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  disposeBitmaps()
})
</script>

<template>
  <div class="ugoira-player">
    <canvas
      v-show="ready"
      ref="canvasRef"
      class="ugoira-canvas"
      :aria-label="`${page.title} · 动图播放，轻点暂停或继续`"
      @pointerdown="onCanvasPointerDown"
      @pointerup="onCanvasPointerUp"
      @pointercancel="tapStart = null"
      @dblclick="onCanvasDoubleClick"
    />
    <MediaImage
      v-if="!ready"
      :src="page.src"
      :preview="page.preview"
      :label="page.title"
      :state="page.state"
      :width="page.width || undefined"
      :height="page.height || undefined"
      :recovery="page.recovery"
      :processing="page.processing"
      :archive="page.archive"
      animation
      :suspend-original="suspendOriginal"
      :prioritize="prioritize"
      @size="(width, height) => emit('size', width, height)"
    />
    <span v-if="ready && !playing" class="ugoira-paused-pill" aria-hidden="true">
      <Icon name="pause" />
    </span>
  </div>
</template>

<style scoped>
.ugoira-player {
  position: relative;
  width: 100%;
  height: 100%;
}

.ugoira-canvas {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  cursor: pointer;
  user-select: none;
  -webkit-user-drag: none;
}

.ugoira-paused-pill {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 48px;
  height: 48px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: #10151ca8;
  color: #fff;
  pointer-events: none;
}

.ugoira-paused-pill :deep(.icon) {
  width: 22px;
  height: 22px;
}
</style>
