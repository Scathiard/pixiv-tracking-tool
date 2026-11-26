<script setup lang="ts">
import { readerHand } from '../state/handMode'

const {value: hand, set} = readerHand
</script>

<template>
  <button type="button" class="reader-hand-mode" aria-label="左手模式"
    :aria-pressed="hand === 'left'" :title="hand === 'left' ? '切换为右手模式' : '切换为左手模式'"
    @click="set(hand === 'left' ? 'right' : 'left')">{{ hand === 'left' ? '左手' : '右手' }}</button>
</template>

<style scoped>
.reader-hand-mode { flex: none; min-width: 44px; min-height: 44px; padding: 4px 8px; font-size: 12px; white-space: nowrap; }
</style>
