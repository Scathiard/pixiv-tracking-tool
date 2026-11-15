<script setup lang="ts">
defineProps<{ rating: number; busy?: boolean }>()
const emit = defineEmits<{ change: [rating: number] }>()
</script>

<template>
  <div class="star-rating" role="group" aria-label="本地评分" :aria-busy="busy || undefined">
    <button v-for="n in 5" :key="n" type="button" :disabled="busy"
      :aria-label="rating === n ? `取消 ${n} 星评分` : `评为 ${n} 星`"
      :title="rating === n ? '再次点击取消评分' : `${n} 星`"
      :aria-pressed="rating === n" :class="{filled: n <= rating}"
      @click.stop="emit('change', rating === n ? 0 : n)">{{ n <= rating ? '★' : '☆' }}</button>
  </div>
</template>

<style scoped>
.star-rating { display: inline-flex; align-items: center; flex: none; }
.star-rating button { display: grid; place-items: center; width: 26px; min-height: 40px; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--muted); font-size: 19px; line-height: 1; touch-action: manipulation; }
.star-rating button.filled { color: #bb8421; }
@media (max-width: 520px) { .star-rating button { width: 24px; } }
</style>
