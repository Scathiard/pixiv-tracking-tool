<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { bookmarkState, ingestBookmark, refreshBookmark, toggleBookmark } from '../state/bookmarks'
import { bookmarkVisual } from '../state/bookmarkFeedback'
import type { BookmarkState } from '../types'
import Icon from './Icon.vue'
const props = defineProps<{workId: number; initial?: BookmarkState; refreshOnMount?: boolean}>()
const emit = defineEmits<{message: [text: string, isError?: boolean]}>()
const state = computed(() => bookmarkState(props.workId))
const visual = computed(() => bookmarkVisual(state.value))
const confirmedAt = computed(() => state.value?.confirmed_at ? new Date(state.value.confirmed_at).toLocaleString('zh-CN') : '')
const title = computed(() => {
  const current = state.value
  const action = visual.value.on ? '点击取消 Pixiv 收藏' : '点击收藏到 Pixiv'
  const status = visual.value.syncing
    ? (current?.kind === 'write'
      ? '正在同步 Pixiv 收藏操作，仍可点击提交操作'
      : visual.value.known
        ? (visual.value.on ? '主站上次确认已收藏，正在核对最新状态' : '主站上次确认未收藏，正在核对最新状态')
        : '正在核对 Pixiv 收藏状态，仍可点击提交操作')
    : visual.value.failed ? current?.error || '收藏操作失败，请重试'
    : !visual.value.known ? current?.error || '收藏状态待核对'
    : current?.value ? '主站已确认收藏' : '主站已确认未收藏'
  return [status, confirmedAt.value ? `最近核实：${confirmedAt.value}` : '', action].filter(Boolean).join('。')
})
watch(() => [props.workId, props.initial] as const, ([id, initial]) => {
  if (initial) ingestBookmark(id, initial)
}, {immediate: true})
onMounted(() => { if (props.refreshOnMount) refreshBookmark(props.workId) })
async function click() {
  try { await toggleBookmark(props.workId) }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '收藏操作失败，请重试', true) }
}
</script>
<template><button type="button" class="bookmark-button" :data-bookmark-state="visual.mode" :class="{on: visual.on, syncing: visual.syncing, unverified: visual.unverified, problem: visual.failed}" :title="title" :aria-label="title" :aria-pressed="visual.known ? visual.on : undefined" :aria-busy="visual.syncing" @click.stop="click"><Icon name="heart" /><span v-if="visual.syncing" class="bookmark-sync-ring" aria-hidden="true"></span><span v-if="visual.failed" class="bookmark-alert" aria-hidden="true">!</span></button></template>
