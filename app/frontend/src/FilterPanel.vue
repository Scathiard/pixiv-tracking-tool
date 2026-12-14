<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { filterCatalogue, warmFilterCatalogue } from './state/filterCatalogue'
import { orderedTags, tagOrderPreference } from './state/tagOrder'
import { readTagValues, selectionCount, selectionQuery, writeTagValues, type FilterSelection } from './state/filterSelection'
import FilterCandidates from './components/FilterCandidates.vue'
import Icon from './components/Icon.vue'
import { builtinScopes, type BuiltinScope } from './state/savedScopes'
const props = defineProps<{query: string; scopeName?: string; saveScope: (name: string, query: string) => Promise<void>
  hiddenBuiltins: BuiltinScope[] | null; savingBuiltins: boolean
  canMoveUp?: boolean; canMoveDown?: boolean}>()
const emit = defineEmits<{apply: [query: string]; close: []; move: [delta: number]; restore: [id: BuiltinScope]}>()
const restorable = computed(() => builtinScopes.filter(item => props.hiddenBuiltins?.includes(item.id)))
const current = new URLSearchParams(props.query)
const naming = ref(props.scopeName !== undefined), name = ref(props.scopeName || '')
const saving = ref(false), saveError = ref(''), nameInput = ref<HTMLInputElement | null>(null)
const search = ref(current.get('q') || ''), favorite = ref(current.get('favorites') === '1'), recent = ref(current.get('recent') === '1')
const levels = [0, 1, 2, 3, 4, 5]
const ratings = ref(current.has('ratings') ? (current.get('ratings') || '').split(',').filter(Boolean).map(Number) : [...levels])
const ratingPresets = [
  {name: '全部', values: levels}, {name: '未评分', values: [0]}, {name: '已评分', values: levels.slice(1)},
  {name: '≥ 4★', values: [4, 5]}, {name: '仅 5★', values: [5]},
]
function toggleRating(level: number) {
  if (ratings.value.length === 6) ratings.value = [level]
  else ratings.value = ratings.value.includes(level) ? ratings.value.filter(n => n !== level) : [...ratings.value, level].sort()
}
function beginName() {
  naming.value = true
  void nextTick(() => nameInput.value?.focus())
}
async function save() {
  if (saving.value) return
  if (!name.value.trim()) { saveError.value = '请填写范围名称'; nameInput.value?.focus(); return }
  saving.value = true
  saveError.value = ''
  try { await props.saveScope(name.value.trim(), queryString()) }
  catch (error) { saveError.value = error instanceof Error ? error.message : '保存失败，请重试' }
  finally { saving.value = false }
}
function selection(key: string): FilterSelection {
  const excluded = current.has(key + '_exclude')
  const name = excluded ? key + '_exclude' : key
  return {all: !current.has(key) && !excluded, values: key === 'tags' ? readTagValues(current, name) : (current.get(name) || '').split(',').filter(Boolean), excluded}
}
const artistSelection = ref(selection('artist_ids')), tagSelection = ref(selection('tags'))
const tagMode = ref<'any' | 'all'>(current.get('tag_mode') === 'all' ? 'all' : 'any')
const catalogue = shallowRef(filterCatalogue.snapshot())
const tagOrder = ref(tagOrderPreference.get())
const artists = computed(() => catalogue.value.artists.value || []), tags = computed(() => catalogue.value.tags.value?.tags || [])
const artistLoading = computed(() => catalogue.value.artists.value === null && !catalogue.value.artists.error)
const tagLoading = computed(() => catalogue.value.tags.value === null && !catalogue.value.tags.error)
const artistError = computed(() => catalogue.value.artists.error), tagError = computed(() => catalogue.value.tags.error)
const artistCandidates = computed(() => artists.value.map(artist => ({value: String(artist.id), label: artist.name,
  detail: artist.mode === 'stopped' ? '已停止追踪' : artist.mode === 'paused' ? '已暂停' : `ID ${artist.pixiv_id}`})))
const tagCandidates = computed(() => {
  const details = new Map(catalogue.value.tags.value?.tag_details?.map(tag => [tag.name, tag]))
  return orderedTags(tags.value, catalogue.value.tags.value?.tag_counts, tagOrder.value).map(tag => {
    const detail = details.get(tag)
    const translation = detail?.source === 'pixiv' && detail.language === 'zh-cn' && detail.translated_name?.trim()
      && detail.translated_name !== tag ? detail.translated_name : undefined
    return {value: tag, label: tag, detail: translation, translated: !!translation}
  })
})
const types = ref(current.has('types') ? (current.get('types') || '').split(',').filter(Boolean) : ['illust', 'manga', 'ugoira'])
const typeOptions = [['illust', '插画'], ['manga', '漫画'], ['ugoira', '动图']]
const hidden = ref(current.get('show_hidden') === '1'), sort = ref(current.get('sort') || 'newest')
const period = ref(current.get('period') || ''), after = ref(current.get('posted_after') || ''), before = ref(current.get('posted_before') || '')
const scrollElement = ref<HTMLElement | null>(null)
const dialog = ref<HTMLElement | null>(null), expanded = ref('type')
const selectedCount = computed(() => (!artistSelection.value.all ? 1 : 0) + (types.value.length !== 3 ? 1 : 0) + (!tagSelection.value.all ? 1 : 0) + (hidden.value ? 1 : 0) + (period.value ? 1 : 0) + (ratings.value.length !== 6 ? 1 : 0))
let previousFocus: HTMLElement | null = null
let unsubscribe: (() => void) | undefined
let unsubscribeOrder: (() => void) | undefined
function loadArtists() { void filterCatalogue.retry('artists') }
function loadTags() { void filterCatalogue.retry('tags') }
function toggleType(value: string) { types.value = types.value.includes(value) ? types.value.filter(item => item !== value) : [...types.value, value] }
function reset() { artistSelection.value = {all: true, values: []}; tagSelection.value = {all: true, values: []}; tagMode.value = 'any'; types.value = ['illust', 'manga', 'ugoira']; hidden.value = false; sort.value = 'newest'; period.value = ''; after.value = before.value = ''; ratings.value = [...levels] }
function queryString() {
  const query = new URLSearchParams(props.query)
  for (const key of ['scope_id', 'artist_ids', 'artist_ids_exclude', 'types', 'tags', 'tags_exclude', 'tag_mode', 'ratings', 'show_hidden', 'sort', 'period', 'posted_after', 'posted_before', 'tz_offset_minutes', 'ceiling', 'as_of', 'page']) query.delete(key)
  if (ratings.value.length !== 6) query.set('ratings', ratings.value.join(','))
  if (naming.value) {
    query.delete('favorites'); query.delete('recent'); query.delete('q')
    if (favorite.value) query.set('favorites', '1')
    if (recent.value) query.set('recent', '1')
    if (search.value.trim()) query.set('q', search.value.trim())
  }
  for (const [key, selected, catalogue] of [['artist_ids', artistSelection.value, artistCandidates.value.map(item => item.value)], ['tags', tagSelection.value, tags.value]] as const) {
    const keepDirect = naming.value || (key === 'tags' && tagMode.value === 'all')
    const value = keepDirect ? (selected.all ? null : selected) : selectionQuery(selected, catalogue)
    if (value) {
      const name = value.excluded ? key + '_exclude' : key
      if (key === 'tags') writeTagValues(query, value.values, name)
      else query.set(name, value.values.join(','))
    }
  }
  if (tagMode.value === 'all' && !tagSelection.value.all) query.set('tag_mode', 'all')
  if (types.value.length !== 3) query.set('types', types.value.join(','))
  if (hidden.value) query.set('show_hidden', '1')
  query.set('sort', sort.value)
  if (period.value) query.set('period', period.value)
  if (period.value === 'custom') { query.set('tz_offset_minutes', current.get('tz_offset_minutes') || String(new Date().getTimezoneOffset())); if (after.value) query.set('posted_after', after.value); if (before.value) query.set('posted_before', before.value) }
  return query.toString()
}
function key(event: KeyboardEvent) {
  if (event.key === 'Escape') { event.preventDefault(); emit('close'); return }
  if (event.key !== 'Tab') return
  const focusable = [...(dialog.value?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled)') || [])].filter(element => element.getClientRects().length)
  const first = focusable[0], last = focusable.at(-1)
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
}
onMounted(async () => { unsubscribe = filterCatalogue.subscribe(value => { catalogue.value = value }); unsubscribeOrder = tagOrderPreference.subscribe(value => { tagOrder.value = value }); previousFocus = document.activeElement as HTMLElement; document.querySelector('#app')?.setAttribute('inert', ''); await nextTick(); dialog.value?.querySelector('button')?.focus(); void warmFilterCatalogue() })
onBeforeUnmount(() => { unsubscribe?.(); unsubscribeOrder?.(); document.querySelector('#app')?.removeAttribute('inert'); void nextTick(() => previousFocus?.focus({preventScroll: true})) })
</script>
<template><div class="filter-overlay" role="presentation" @click.self="emit('close')"><section ref="dialog" class="filter-panel" role="dialog" aria-modal="true" aria-label="筛选作品" @keydown="key"><header class="filter-panel-head"><h2>{{ naming ? (scopeName ? '编辑范围' : '添加范围') : '筛选作品' }}</h2><button class="quiet" aria-label="关闭筛选" @click="emit('close')"><Icon name="close" /></button></header><p v-if="!naming" class="filter-panel-summary">已选 {{ selectedCount }} 项筛选条件</p><div ref="scrollElement" class="filter-scroll">
  <section v-if="scopeName === '' && restorable.length" class="filter-section scope-editor">
    <span>已隐藏的内置范围</span>
    <div class="filter-chips">
      <button v-for="item in restorable" :key="item.id" class="filter-chip" :disabled="savingBuiltins"
        @click="emit('restore', item.id)">恢复{{ item.name }}</button>
    </div>
  </section>
  <section v-if="naming" class="filter-section scope-editor">
    <label>范围名称<input ref="nameInput" v-model="name" maxlength="32" placeholder="例如：高分漫画" @keyup.enter="save"></label>
    <label>搜索<input v-model="search" maxlength="200" type="search" placeholder="作品、画师或标签"></label>
    <div class="filter-chips"><button class="filter-chip" :aria-pressed="favorite" :class="{active: favorite}" @click="favorite = !favorite">只看收藏</button><button class="filter-chip" :aria-pressed="recent" :class="{active: recent}" @click="recent = !recent">最近存入</button></div>
    <div v-if="scopeName" class="scope-order"><span>侧栏顺序</span><button :disabled="!canMoveUp" @click="emit('move', -1)">上移</button><button :disabled="!canMoveDown" @click="emit('move', 1)">下移</button></div>
  </section>
  <section class="filter-section"><button class="filter-section-title" :aria-expanded="expanded === 'type'" @click="expanded = expanded === 'type' ? '' : 'type'">作品类型 <small>{{ types.length }} / 3 已选</small><Icon name="down" /></button><div v-if="expanded === 'type'" class="filter-section-body"><div class="filter-selection-actions"><button @click="types = typeOptions.map(item => item[0]!)">全选</button><button @click="types = typeOptions.map(item => item[0]!).filter(value => !types.includes(value))">反选</button><button @click="types = []">清空选择</button></div><div class="filter-chips"><button v-for="[value,label] in typeOptions" :key="value" class="filter-chip" :class="{active: types.includes(value!)}" :aria-pressed="types.includes(value!)" @click="toggleType(value!)">{{ label }}</button></div><p v-if="!types.length" class="empty-selection">未选择作品类型，应用后无作品</p></div></section>
  <section class="filter-section"><button class="filter-section-title" :aria-expanded="expanded === 'artists'" @click="expanded = expanded === 'artists' ? '' : 'artists'">画师 <small>{{ artistSelection.all ? '全部画师' : selectionCount(artistSelection, artistCandidates.map(item => item.value)) + ' 位已选' }}</small><Icon name="down" /></button><div v-if="expanded === 'artists'" class="filter-section-body"><FilterCandidates :scroll-element="scrollElement" label="画师" :candidates="artistCandidates" :selection="artistSelection" :loading="artistLoading" :refreshing="catalogue.artists.loading && !artistLoading" :error="artistError" @change="artistSelection = $event" @retry="loadArtists" /></div></section>
  <section class="filter-section"><button class="filter-section-title" :aria-expanded="expanded === 'tags'" @click="expanded = expanded === 'tags' ? '' : 'tags'">标签 <small>{{ tagSelection.all ? '全部标签' : selectionCount(tagSelection, tags) + ' 项已选' + (tagMode === 'all' ? ' · 同时满足' : '') }}</small><Icon name="down" /></button><div v-if="expanded === 'tags'" class="filter-section-body"><div class="filter-chips tag-mode-chips" role="group" aria-label="标签匹配模式"><button class="filter-chip" :class="{active: tagMode === 'any'}" :aria-pressed="tagMode === 'any'" @click="tagMode = 'any'">匹配任意（或）</button><button class="filter-chip" :class="{active: tagMode === 'all'}" :aria-pressed="tagMode === 'all'" @click="tagMode = 'all'">同时满足（且）</button></div><small class="tag-mode-hint">{{ tagMode === 'any' ? '匹配任意一个已选标签；候选来自全部本地作品。' : tagSelection.excluded ? '当前为反选排除状态；将排除包含任一未选标签的作品。' : '作品必须同时包含全部已选标签；候选来自全部本地作品。' }}</small><FilterCandidates :scroll-element="scrollElement" label="标签" :candidates="tagCandidates" :selection="tagSelection" :loading="tagLoading" :refreshing="catalogue.tags.loading && !tagLoading" :error="tagError" @change="tagSelection = $event" @retry="loadTags" /></div></section>
  <section class="filter-section"><button class="filter-section-title" :aria-expanded="expanded === 'dates'" @click="expanded = expanded === 'dates' ? '' : 'dates'">投稿时间 <small>{{ period || '不限' }}</small><Icon name="down" /></button><div v-if="expanded === 'dates'" class="filter-section-body"><select v-model="period" aria-label="投稿时间"><option value="">不限</option><option value="24h">24 小时内</option><option value="week">一周内</option><option value="month">一个月内</option><option value="half_year">半年内</option><option value="year">一年内</option><option value="custom">指定期间</option></select><p class="date-basis">按当前设备日期筛选；起止两天均包含。旧记录没有时区证据，仍按原记录时间保留。</p><div v-if="period === 'custom'" class="filter-dates"><label>从<input v-model="after" type="date"></label><label>到<input v-model="before" type="date"></label></div></div></section>
  <section class="filter-section"><button class="filter-section-title" :aria-expanded="expanded === 'rating'" @click="expanded = expanded === 'rating' ? '' : 'rating'">本地评分 <small>{{ ratings.length === 6 ? '全部' : ratings.length + ' 项已选' }}</small><Icon name="down" /></button>
    <div v-if="expanded === 'rating'" class="filter-section-body"><div class="filter-selection-actions"><button v-for="preset in ratingPresets" :key="preset.name" :aria-pressed="ratings.join() === preset.values.join()" @click="ratings = [...preset.values]">{{ preset.name }}</button></div><div class="filter-chips"><button v-for="n in levels" :key="n" class="filter-chip" :class="{active: ratings.includes(n)}" :aria-pressed="ratings.includes(n)" @click="toggleRating(n)">{{ n ? n + '★' : '未评 (0★)' }}</button></div></div></section>
  <section class="filter-section"><label class="filter-check">排序 <select v-model="sort" aria-label="筛选排序"><option value="newest">最新投稿</option><option value="oldest">最早投稿</option><option value="added">最近存入</option><option value="title">作品名称</option><option value="rating_desc">评分从高到低</option><option value="rating_asc">评分从低到高</option></select></label></section>
  <section class="filter-section"><label class="filter-check"><input v-model="hidden" type="checkbox">显示已隐藏作品</label></section>
</div><p v-if="saveError" class="scope-error" role="alert">{{ saveError }}</p><footer class="filter-panel-foot"><button class="softbtn" @click="reset">重置</button><button v-if="!naming" class="softbtn" @click="beginName">+ 存入侧栏范围</button><button v-if="naming && props.scopeName === undefined" class="softbtn" :disabled="saving" @click="naming = false; saveError = ''">取消保存</button><button v-if="naming" class="primary" :disabled="saving" @click="save">保存为侧栏范围</button><button v-else class="primary" @click="emit('apply', queryString())">应用筛选</button></footer></section></div></template>
<style scoped>
.scope-editor { display: grid; gap: 12px; }
.scope-editor label { display: grid; gap: 4px; font-size: 13px; }
.scope-order { display: flex; align-items: center; gap: 8px; }
.scope-error { margin: 4px 16px; color: var(--danger); }
.filter-selection-actions{flex-wrap:wrap}.empty-selection{font-size:12px;color:var(--muted);margin:10px 0}
.tag-mode-chips{margin-bottom:6px}.tag-mode-hint{margin-bottom:6px;color:var(--muted)}
</style>
