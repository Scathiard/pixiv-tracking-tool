<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, url, write } from '../api'
import { sourceInaccessible, sourceStatusLabel, type Artist } from '../types'
import { LatestIntent, ReadLifecycle } from '../interaction'
import { activeStates, phaseStatus, type Operation } from '../state/taskProgress'
import { invalidateFilterCatalogue } from '../state/filterCatalogue'
import { artistSortPreference, artistSorts, type ArtistSort } from '../state/artistOrder'
import ArtistReorderList from '../components/ArtistReorderList.vue'
import Icon from '../components/Icon.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import MediaImage from '../MediaImage.vue'
import RestrictionBadge from '../components/RestrictionBadge.vue'
const props = defineProps<{artistId?: number | null; navigationArtistId?: number | null; navigationPending?: boolean; navigationError?: string}>()
const emit = defineEmits<{works: [id: number]; work: [artistId: number, workId: number]; message: [text: string, isError?: boolean]; taskQueued: [id: string]; retryNavigation: []}>()
const artists = ref<Artist[]>([]), total = ref(0), offset = ref(0), query = ref(''), draft = ref('')
const navigationOnCard = computed(() => artists.value.some(artist => artist.id === props.navigationArtistId))
const layout = ref<'grid' | 'row'>('grid'), loading = ref(false), error = ref(''), busy = ref(false)
interface Identity {user_id: string; name: string; biography?: string | null; avatar_url?: string | null; artist_id?: number | null}
interface CheckStatus {checked_at: string | null; operation: {id: string; state: string; result: {outcome?: string}; finished_at: string | null} | null}
const previews = ref<Identity[]>([]), selectedIdentity = ref<Identity | null>(null), previewError = ref(''), previewLoading = ref(false)
const sort = ref<ArtistSort>('added_desc'), ordering = ref(false)
const menu = ref<number | null>(null)
const searching = computed(() => !props.artistId && !!draft.value.trim())
const remoteOpen = computed(() => previewLoading.value || previewError.value || previews.value.length)
const previewRequest = new LatestIntent()
const checkStatuses = ref(new Map<number, CheckStatus>())
const checkStatusReads = new ReadLifecycle(), checkStatusError = ref('')
const artistList = ref<HTMLElement | null>(null), previewWidth = ref(130)
const previewStyle = computed(() => ({'--artist-preview-width': `${previewWidth.value}px`, '--artist-preview-height': `${previewWidth.value * 2 / 3}px`}))
let resize: ResizeObserver | null = null
function sizePreviews() {
  const width = artistList.value?.clientWidth
  if (!width) return
  // Derive both layouts from the same hypothetical grid, including card
  // borders, padding and two gaps. Three full cards fit without shrinking art
  // further when changing to the list layout.
  const columns = window.matchMedia('(max-width:680px)').matches ? 1 : 2
  previewWidth.value = Math.max(36, ((width - (columns - 1) * 18) / columns - 42 - 20) / 3)
}
const deleteTarget = ref<Artist | null>(null)
const checks = ref(new Map<number, string>())
const sourceChecks = ref(new Map<number, {text: string; failed: boolean}>())
const sourceReads = new ReadLifecycle()
let sourceTimer = 0, sourceOffset = 0, sourceDisposed = false
const request = new LatestIntent()
const drag = {id: -1, x: 0, left: 0, moved: false, target: null as HTMLElement | null}
let timer = 0, generation = 0, suppressClickUntil = 0
const LIMIT = 50
async function load(reset = false) {
  checkStatusReads.cancel()
  if (reset) offset.value = 0
  const epoch = ++generation, ticket = request.begin()
  loading.value = true; error.value = ''
  try {
    if (props.artistId) {
      const artist = await api<Artist>(`/api/artists/${props.artistId}`, {signal: ticket.signal})
      if (epoch === generation) { artists.value = [artist]; total.value = 1 }
    } else {
      const data = await api<{items: Artist[]; total: number}>(url('/api/artists', '', {offset: offset.value, limit: LIMIT, q: query.value, sort: sort.value}), {signal: ticket.signal})
      if (epoch === generation) { artists.value = data.items; total.value = data.total }
    }
  } catch (failure) { if (epoch === generation && ticket.current()) error.value = failure instanceof Error ? failure.message : '画师列表暂时无法读取' }
  finally { if (epoch === generation && ticket.current()) { loading.value = false; void nextTick(sizePreviews); void loadCheckStatuses(epoch) } }
}
async function checkSource(artist: Artist) {
  if (checks.value.has(artist.id)) return
  checks.value.set(artist.id, '')
  sourceChecks.value.set(artist.id, {text: '正在提交主页核对…', failed: false})
  try {
    const data = await api<{operation?: {id: string}; id?: string; operation_id?: string}>(`/api/artists/${artist.id}/check-source`, {method: 'POST'})
    const operationId = data.operation?.id || data.operation_id || data.id
    if (!operationId) throw new Error('未能确认核对任务，请重试')
    checks.value.set(artist.id, operationId)
    sourceChecks.value.set(artist.id, {text: '已排队核对主站主页，等待处理', failed: false})
    emit('taskQueued', operationId)
    emit('message', `已排队核对 ${artist.name} 的主站主页，进度见任务提示`)
    void pollSourceChecks()
  } catch (failure) {
    checks.value.delete(artist.id)
    sourceChecks.value.set(artist.id, {text: failure instanceof Error ? failure.message : '主页核对未能提交', failed: true})
    emit('message', failure instanceof Error ? failure.message : '主页核对未能提交', true)
  }
}
function pollSourceChecks() {
  clearTimeout(sourceTimer)
  if (sourceDisposed || document.hidden) return Promise.resolve()
  const visible = new Set(artists.value.map(artist => artist.id))
  const tracked = [...checks.value].filter(([id, operation]) => operation && visible.has(id))
  if (!tracked.length) return Promise.resolve()
  const batch = Array.from({length: Math.min(4, tracked.length)}, (_, i) => tracked[(sourceOffset + i) % tracked.length]!)
  sourceOffset = (sourceOffset + batch.length) % tracked.length
  type SourceOperation = Operation & {items?: {result?: {message?: string}}[]}
  return sourceReads.run(batch.map(([, id]) => id).join(','), signal => Promise.all(batch.map(async ([artistId, id]) => {
    try { return {artistId, id, operation: await api<SourceOperation>(`/api/tasks/${encodeURIComponent(id)}?limit=1`, {signal})} }
    catch (failure) { return {artistId, id, failure} }
  })), results => {
    for (const result of results) {
      if (checks.value.get(result.artistId) !== result.id) continue
      if (!result.operation) { sourceChecks.value.set(result.artistId, {text: '核对状态暂时无法读取，正在重试；任务结果尚未确认', failed: true}); continue }
      const operation = result.operation
      if (activeStates.has(operation.state)) {
        sourceChecks.value.set(result.artistId, {text: phaseStatus(operation), failed: false})
      } else {
        checks.value.delete(result.artistId)
        const failed = ['failed', 'partial_failure'].includes(operation.result.outcome || '')
        const reason = operation.items?.[0]?.result?.message || '请查看处理日志'
        sourceChecks.value.set(result.artistId, {text: failed ? `主页核对未完成：${reason}${reason.includes('保留') ? '' : '；最近来源事实保留'}` : operation.state === 'finished' ? '主页核对已完成' : '主页核对已停止', failed})
        if (!failed) refreshArtists()
      }
    }
  }, () => {}, () => { if (!sourceDisposed && !document.hidden) sourceTimer = window.setTimeout(() => { void pollSourceChecks() }, 2500) })
}
function refreshArtists() { if (document.visibilityState === 'visible') void load() }
function taskCompleted(event: Event) {
  const id = (event as CustomEvent<{id: string}>).detail?.id
  if ([...checks.value.values()].includes(id || '')) void pollSourceChecks()
  refreshArtists()
}
function visibilityChanged() {
  if (document.visibilityState === 'visible') { refreshArtists(); void pollSourceChecks() }
  else { request.cancel(); checkStatusReads.cancel(); sourceReads.cancel(); clearTimeout(sourceTimer); generation++; loading.value = false }
}
function search() {
  identityInput()
  clearTimeout(timer)
  request.cancel()
  generation++
  artists.value = []
  total.value = 0
  loading.value = true
  error.value = ''
  timer = window.setTimeout(() => { query.value = draft.value.trim(); void load(true) }, 280)
}
function changeSort(value: ArtistSort) {
  sort.value = value
  try { localStorage.setItem('pixiv-local-artist-sort', value) } catch { /* optional */ }
  clearTimeout(timer)
  query.value = draft.value.trim()
  void load(true)
}
function finishOrder(saved: boolean) {
  ordering.value = false
  if (saved) { changeSort('custom'); emit('message', '已保存画师顺序') }
  else void load()
}
function closeOutside(event: Event) {
  if (menu.value !== null && !(event.target as Element).closest('.artist-more')) menu.value = null
}
function dismissMenu(event: KeyboardEvent) {
  if (menu.value === null) return
  menu.value = null
  ;(event.currentTarget as HTMLElement).querySelector('button')?.focus()
}
async function lookupIdentity() {
  const query = draft.value.trim()
  if (!query || previewLoading.value || busy.value) return
  const ticket = previewRequest.begin(); previewLoading.value = true; previewError.value = ''; selectedIdentity.value = null; previews.value = []
  try {
    const result = await api<{items: Identity[]; identity: boolean}>(url('/api/artists/preview', '', {query}), {signal: ticket.signal})
    if (!ticket.current()) return
    previews.value = result.items
    if (result.identity) selectedIdentity.value = result.items[0] || null
    if (!result.items.length) previewError.value = '没有找到画师，请换个名称或使用用户 ID / 主页地址'
  } catch (failure) {
    if (ticket.current()) previewError.value = 'Pixiv 查询未完成，请检查登录和网络连接。' + (failure instanceof Error ? failure.message : '')
  }
  finally { if (ticket.current()) previewLoading.value = false }
}
async function chooseIdentity(identity: Identity) {
  if (identity.artist_id != null) { emit('works', identity.artist_id); return }
  const ticket = previewRequest.begin(); previewLoading.value = true; previewError.value = ''
  try { const result = await api<Identity>(`/api/artists/preview/${identity.user_id}`, {signal: ticket.signal}); if (ticket.current()) selectedIdentity.value = result }
  catch (failure) { if (ticket.current()) previewError.value = failure instanceof Error ? failure.message : '无法确认画师身份，请重试' }
  finally { if (ticket.current()) previewLoading.value = false }
}
function identityInput() { previewRequest.cancel(); selectedIdentity.value = null; previews.value = []; previewLoading.value = false; previewError.value = '' }
async function addArtist() {
  const identity = selectedIdentity.value
  if (!identity || previewLoading.value) return
  if (identity.artist_id != null) { emit('works', identity.artist_id); return }
  busy.value = true
  try {
    const result = await write<{operation_id?: string}>('/api/artists', {pixiv_id: identity.user_id})
    invalidateFilterCatalogue('artists')
    if (result.operation_id) emit('taskQueued', result.operation_id)
    if (selectedIdentity.value === identity) {
      clearTimeout(timer); draft.value = query.value = ''; identityInput()
    }
    emit('message', '画师已加入，正在检查新作')
    await load(true)
  }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '未能添加画师', true) }
  finally { busy.value = false }
}
async function checkNewWorks(artist: Artist) {
  if (checkStatuses.value.get(artist.id)?.operation && ['queued', 'planning', 'ready', 'running', 'paused', 'interrupted'].includes(checkStatuses.value.get(artist.id)!.operation!.state)) return
  try { const result = await write<{operation_id: string}>('/api/tasks', {kind:'check', artist_ids:[artist.id]}); emit('taskQueued', result.operation_id); emit('message', `已排队检查 ${artist.name} 的新作品`); await loadCheckStatuses(generation) }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '检查未能提交', true) }
}
function loadCheckStatuses(epoch: number) {
  if (!artists.value.length || epoch !== generation || document.hidden) return Promise.resolve()
  const path = url('/api/artists/check-status', '', {artist_ids: artists.value.map(artist => artist.id).join(',')})
  return checkStatusReads.run(`${epoch}:${path}`, signal => api<{items: Record<string, CheckStatus>}>(path, {signal}), data => {
    if (epoch !== generation) return
    checkStatusError.value = ''
    for (const [id, status] of Object.entries(data.items)) checkStatuses.value.set(Number(id), status)
  }, failure => { checkStatusError.value = failure instanceof Error ? failure.message : '检查状态暂时无法读取' })
}
function checkLabel(artist: Artist) {
  const status = checkStatuses.value.get(artist.id), operation = status?.operation
  if (operation && ['queued', 'planning', 'ready', 'running', 'paused', 'interrupted'].includes(operation.state)) return operation.state === 'running' ? '正在检查新作' : operation.state === 'paused' ? '检查已暂停' : '已排队检查'
  const checked = status?.checked_at || (artist.last_checked_at ? artist.last_checked_at + 'Z' : null)
  const latestAttempt = operation?.finished_at && (!checked || new Date(operation.finished_at) >= new Date(checked))
  const date = latestAttempt ? operation!.finished_at : checked
  const time = date ? new Date(date).toLocaleString('zh-CN', {hour12:false}) : '尚未完成检查'
  return `${time}${latestAttempt && operation?.result.outcome === 'failed' ? ' · 上次未完成，请查看日志' : latestAttempt && operation?.result.outcome === 'partial_failure' ? ' · 上次部分未完成，请查看日志' : checked ? ' · 上次检查完成' : ''}`
}
async function track(artist: Artist, mode: Artist['mode']) {
  busy.value = true
  try {
    await write(`/api/artists/${artist.id}/tracking`, {mode}, 'PATCH')
    artist.mode = mode
    artist.auto_pause_reason = null
    invalidateFilterCatalogue('artists')
    emit('message', mode === 'active' ? '已恢复追踪' : mode === 'paused' ? '已暂停追踪' : '已停止追踪，保留存档')
  }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '画师状态未能更改', true) }
  finally { busy.value = false }
}
async function deleteArtist() {
  const artist = deleteTarget.value
  if (!artist) return
  deleteTarget.value = null; busy.value = true
  try { await api(`/api/artists/${artist.id}?delete_files=true`, {method: 'DELETE'}); invalidateFilterCatalogue(); emit('message', `${artist.name} 的删除任务已提交，结果可在设置的处理日志查看`); await load(true) }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '画师存档未能删除', true) }
  finally { busy.value = false }
}
function stripDown(event: PointerEvent) {
  if (event.pointerType === 'touch' || event.button !== 0) return
  const target = event.currentTarget as HTMLElement
  drag.id = event.pointerId; drag.x = event.clientX; drag.left = target.scrollLeft; drag.moved = false; drag.target = target
}
function stripMove(event: PointerEvent) {
  if (event.pointerId !== drag.id || !drag.target) return
  const dx = event.clientX - drag.x
  if (Math.abs(dx) > 6) { drag.moved = true; drag.target.classList.add('dragging') }
  if (drag.moved) { drag.target.scrollLeft = drag.left - dx; event.preventDefault() }
}
function stripUp(event: PointerEvent) {
  if (event.pointerId !== drag.id) return
  if (drag.moved) suppressClickUntil = Date.now() + 400
  drag.target?.classList.remove('dragging'); drag.id = -1; drag.target = null
}
function openWork(artistId: number, workId: number) { if (Date.now() >= suppressClickUntil) emit('work', artistId, workId) }
watch(() => props.artistId, () => {
  clearTimeout(timer); draft.value = query.value = ''; identityInput()
  ordering.value = false; menu.value = null; void load(true)
})
onMounted(() => {
  try { sort.value = artistSortPreference(localStorage.getItem('pixiv-local-artist-sort')) } catch { /* optional */ }
  document.addEventListener('pointerdown', closeOutside)
  document.addEventListener('focusin', closeOutside)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', closeOutside)
  document.removeEventListener('focusin', closeOutside)
})
watch(artists, () => { void pollSourceChecks() })
onBeforeUnmount(() => { sourceDisposed = true; sourceReads.dispose(); clearTimeout(sourceTimer) })
onMounted(() => { resize = new ResizeObserver(sizePreviews); if (artistList.value) resize.observe(artistList.value); try { layout.value = localStorage.getItem('pixiv-local-artist-layout') === 'row' ? 'row' : 'grid' } catch { /* optional */ }; void load(); window.addEventListener('archive-updated', refreshArtists); window.addEventListener('task-completed', taskCompleted); document.addEventListener('visibilitychange', visibilityChanged) })
onBeforeUnmount(() => { resize?.disconnect(); previewRequest.cancel(); checkStatusReads.dispose(); generation++; request.cancel(); clearTimeout(timer); window.removeEventListener('archive-updated', refreshArtists); window.removeEventListener('task-completed', taskCompleted); document.removeEventListener('visibilitychange', visibilityChanged) })
function setLayout(next: 'grid' | 'row') { layout.value = next; try { localStorage.setItem('pixiv-local-artist-layout', next) } catch { /* optional */ } }
</script>
<template>
  <section class="subpage artists-page">
    <ArtistReorderList v-if="ordering" @saved="finishOrder(true)" @cancel="finishOrder(false)" />
    <div v-show="!ordering">
    <p v-if="navigationPending && !navigationOnCard" class="notice" role="status">正在读取画师作品…</p>
    <p v-if="navigationError && !navigationOnCard" class="notice error" role="alert">{{ navigationError }} <button @click="emit('retryNavigation')">重试</button></p>
    <p v-if="checkStatusError" class="muted" role="status">检查状态暂不可得：{{ checkStatusError }}</p>
    <div class="artists-heading"><h1>我的画师</h1><span v-if="!artistId" class="muted">{{ total }} 位画师</span></div>
    <div class="artists-toolbar">
      <template v-if="!artistId">
        <form class="artist-search" @submit.prevent="lookupIdentity">
          <label class="search-field"><Icon name="search" />
            <input v-model="draft" type="search" maxlength="200" placeholder="名称、账号、Pixiv ID 或主页地址" aria-label="搜索画师"
              @input="!($event as InputEvent).isComposing && search()" @compositionend="search">
          </label>
          <button class="primary" :disabled="!searching || busy || previewLoading">{{ previewLoading ? '正在查询…' : '查找远端 / 添加新画师' }}</button>
        </form>
        <div class="artist-sort">
          <select aria-label="画师排序" :value="sort" @change="changeSort(($event.target as HTMLSelectElement).value as ArtistSort)">
            <option v-for="(label, key) in artistSorts" :value="key" :key="key">{{ label }}</option>
          </select>
          <span :title="searching ? '清空搜索后再调整顺序' : undefined"><button :disabled="searching || busy" @click="ordering = true">调整顺序</button></span>
        </div>
      </template>
      <div class="artist-layout-switch" aria-label="画师排列"><button :class="{active: layout === 'grid'}" :aria-pressed="layout === 'grid'" @click="setLayout('grid')"><Icon name="grid" />网格</button><button :class="{active: layout === 'row'}" :aria-pressed="layout === 'row'" @click="setLayout('row')"><Icon name="list" />列表</button></div>
    </div>
    <p v-if="searching" class="muted order-hint">清空搜索后可调整顺序</p>
    <p v-if="error" class="notice error" role="alert">{{ error }} <button @click="load()">重试</button></p>
    <p v-if="!loading && !artists.length && !error" class="muted">{{ searching ? '本地没有匹配的画师' : '还没有画师，输入名称或主页地址查找并添加。' }}</p>
    <div ref="artistList" class="artists-list" :class="[layout, {'local-matches': searching}]" :style="previewStyle">
      <article v-for="artist in artists" :key="artist.id" class="artist-profile">
        <div class="artist-more" @keydown.esc.stop="dismissMenu">
          <button class="quiet more-trigger" :aria-label="'更多操作 ' + artist.name" :aria-expanded="menu === artist.id"
            @click="menu = menu === artist.id ? null : artist.id">⋯</button>
          <div v-if="menu === artist.id" class="artist-actions" role="group" aria-label="画师管理" @click="menu = null">
            <button class="quiet" :disabled="busy" @click="track(artist, artist.mode === 'active' ? 'paused' : 'active')">{{ artist.mode === 'active' ? '暂停追踪' : '恢复追踪' }}</button>
            <button v-if="artist.mode !== 'stopped'" class="quiet" :disabled="busy" @click="track(artist, 'stopped')">停止追踪，保留存档</button>
            <button class="quiet artist-check-new" :disabled="busy || !!checkStatuses.get(artist.id)?.operation && ['queued', 'planning', 'ready', 'running', 'paused', 'interrupted'].includes(checkStatuses.get(artist.id)!.operation!.state)" @click="checkNewWorks(artist)">检查这位画师新作</button>
            <button class="quiet artist-check-source" :disabled="checks.has(artist.id)" @click="checkSource(artist)">{{ checks.has(artist.id) ? '已排队核对' : '核对主站主页' }}</button>
            <button class="danger-link" :disabled="busy" @click="deleteTarget = artist">删除存档</button>
            <a class="artist-pixiv-link" :href="`https://www.pixiv.net/users/${encodeURIComponent(artist.pixiv_id)}`" target="_blank" rel="noopener noreferrer" :aria-label="`在 Pixiv 查看 ${artist.name}`">Pixiv 主页 <Icon name="external" /></a>
          </div>
        </div>
        <div class="artist-identity">
          <div class="artist-profile-head">
            <button class="artist-avatar-link quiet" :aria-label="'查看 ' + artist.name + ' 的本地作品'" @click="emit('works', artist.id)">
              <img v-if="artist.avatar" class="artist-avatar" :class="{'source-deleted': sourceInaccessible(artist.availability)}" :src="artist.avatar" :alt="`${artist.name}头像`" loading="lazy" decoding="async"><span v-else class="artist-avatar avatar-empty" :class="{'source-deleted': sourceInaccessible(artist.availability)}" aria-hidden="true"><Icon name="artists" /></span>
            </button>
            <div>
              <h2><button class="artist-name quiet" :aria-label="artist.name + ' 的全部作品'" @click="emit('works', artist.id)">{{ artist.name }}</button></h2>
              <span v-if="searching" class="local-badge">本地已存档</span>
              <small>{{ artist.work_count ?? 0 }} 件作品 · {{ artist.mode === 'active' ? '追踪中' : artist.mode === 'paused' ? '已暂停' : '已停止' }}</small><p v-if="artist.auto_pause_reason" class="artist-auto-pause">{{ artist.auto_pause_reason }}，已自动暂停追踪</p>
            </div>
          </div>
          <p v-if="sourceStatusLabel(artist.availability, 'artist')" class="artist-source-status">{{ sourceStatusLabel(artist.availability, 'artist') }}<span v-if="artist.availability?.reason"> · {{ artist.availability.reason }}</span></p><p class="artist-last-check">{{ checkLabel(artist) }}</p><p class="artist-bio">{{ artist.biography || '暂无画师简介' }}</p>
        </div>
      <div class="artist-workarea"><div class="artist-workbar"><span>最近保存</span><div class="strip-nav artist-controls">
        <button class="text-link" :aria-busy="navigationPending && navigationArtistId === artist.id" @click="emit('works', artist.id)">{{ navigationPending && navigationArtistId === artist.id ? '正在读取…' : '查看全部作品' }}</button>
        <button :aria-label="`向左看 ${artist.name} 的作品`" @click="($event.currentTarget as HTMLElement).closest('.artist-workarea')?.querySelector('.artist-recent-strip')?.scrollBy({left: -250, behavior: 'smooth'})"><Icon name="left" /></button><button :aria-label="`向右看 ${artist.name} 的作品`" @click="($event.currentTarget as HTMLElement).closest('.artist-workarea')?.querySelector('.artist-recent-strip')?.scrollBy({left: 250, behavior: 'smooth'})"><Icon name="right" /></button></div></div><div class="artist-recent-strip" @pointerdown="stripDown" @pointermove="stripMove" @pointerup="stripUp" @pointercancel="stripUp"><button v-for="work in (artist.recent_works || []).slice(0, 12)" :key="work.id" class="artist-work" @click="openWork(artist.id, work.id)"><div class="artist-work-image"><MediaImage :src="work.thumbnail" :label="work.title" thumbnail /><RestrictionBadge :value="work.x_restrict" /></div><span>{{ work.title }}</span></button><p v-if="!artist.recent_works?.length" class="muted">还没有本地作品</p></div></div>
      <p v-if="sourceChecks.get(artist.id)" class="artist-source-check" :class="{error: sourceChecks.get(artist.id)?.failed}" role="status">{{ sourceChecks.get(artist.id)?.text }}</p>
      <p v-if="navigationError && navigationArtistId === artist.id" class="artist-navigation-error notice error" role="alert">{{ navigationError }} <button @click="emit('retryNavigation')">重试</button></p>
    </article></div>
    <nav v-if="!artistId && total > LIMIT" class="pagination" aria-label="画师页码"><button :disabled="offset === 0 || loading" @click="offset = Math.max(0, offset - LIMIT); load()">上一页</button><span>第 {{ Math.floor(offset / LIMIT) + 1 }} / {{ Math.ceil(total / LIMIT) }} 页</span><button :disabled="offset + LIMIT >= total || loading" @click="offset += LIMIT; load()">下一页</button></nav>
    <section v-if="!artistId && remoteOpen" class="artist-add-panel" aria-label="Pixiv 远端候选">
      <h2>Pixiv 远端候选</h2>
      <p v-if="previewError" class="error" role="alert">{{ previewError }}</p>
      <p v-if="previewLoading" class="muted" role="status">正在查询 Pixiv…</p>
      <div v-if="!selectedIdentity" class="identity-results">
        <button v-for="identity in previews" :key="identity.user_id" class="identity-choice" :disabled="previewLoading" @click="chooseIdentity(identity)">
          <img v-if="identity.avatar_url" :src="identity.avatar_url" alt="" referrerpolicy="no-referrer">
          <span>{{ identity.name }}<small>ID {{ identity.user_id }}{{ identity.artist_id != null ? ' · 已在本地，查看作品' : ' · 查看身份' }}</small></span>
        </button>
      </div>
      <article v-if="selectedIdentity" class="identity-confirm"><img v-if="selectedIdentity.avatar_url" :src="selectedIdentity.avatar_url" :alt="`${selectedIdentity.name}头像`" referrerpolicy="no-referrer"><div><h2>{{ selectedIdentity.name }}</h2><p>Pixiv ID {{ selectedIdentity.user_id }}</p><p class="identity-biography">{{ selectedIdentity.biography || '暂无画师简介' }}</p><a :href="`https://www.pixiv.net/users/${selectedIdentity.user_id}`" target="_blank" rel="noopener noreferrer">打开 Pixiv 主页</a><button class="primary" :disabled="busy || previewLoading" @click="addArtist">{{ selectedIdentity.artist_id != null ? '已在本地，查看作品' : '确认身份并添加' }}</button></div></article>
      <button v-if="selectedIdentity && previews.length > 1" class="text-link" @click="selectedIdentity = null">返回候选列表</button>
    </section>
    </div>
    <ConfirmDialog v-if="deleteTarget" title="删除画师存档" :description="`将永久删除 ${deleteTarget.name} 的本地作品和文件。这项操作无法撤销。`" action="永久删除" danger @cancel="deleteTarget = null" @confirm="deleteArtist" />
  </section>
</template>

<style scoped>
.artists-heading{margin-bottom:14px}
.artists-toolbar,.artist-sort,.artist-search,.artist-search .search-field{display:flex;align-items:center;gap:8px}
.artists-toolbar{flex-wrap:wrap}
.artist-search{flex:1 1 410px;min-width:0}
.artist-search .search-field{flex:1;min-width:0;max-width:none;position:relative}
.artist-search .icon{position:absolute;left:12px;color:var(--muted)}
.artist-search input{padding-left:38px;width:100%}
.artist-search button,.artist-sort button,.artist-sort select{font-size:13px;white-space:nowrap}
.order-hint{font-size:12px;margin:-10px 0 16px}
.artist-profile{position:relative}
.local-matches .artist-profile{border-color:var(--accent)}
.local-badge{display:inline-block;background:var(--surface2);color:var(--accent);padding:2px 6px;border-radius:5px;font-size:12px;margin-right:6px;font-weight:600}
.artist-profile-head{padding-right:36px}
.artist-avatar-link,.artist-name{padding:0;min-height:0}
.artist-avatar-link{border-radius:50%}
.artist-name{font:inherit;text-align:left;overflow-wrap:anywhere}
.artist-name:hover{color:var(--accent)}
.artist-more{position:absolute;right:9px;top:9px}
.more-trigger{width:42px;height:42px;font-size:22px}
.artist-actions{position:absolute;right:0;top:100%;width:198px;z-index:5;padding:5px;background:var(--surface);border:1px solid var(--line);border-radius:10px;box-shadow:0 8px 24px var(--shadow)}
.artist-actions button,.artist-actions a{width:100%;font-size:13px;min-height:42px;justify-content:flex-start;padding:7px 12px;border-radius:7px}
.artist-actions a:hover{background:var(--surface2)}
.strip-nav.artist-controls{gap:3px;flex-wrap:nowrap}
.strip-nav .text-link{width:auto;white-space:nowrap}
@container(min-width:781px){
  .artists-list.row .artist-profile-head{padding-right:0}
  .artists-list.row .artist-workbar{padding-right:38px}
}
@media(max-width:540px){
  .artists-toolbar .artist-search{display:grid;grid-template-columns:minmax(0,1fr)}
  .artist-layout-switch button,.artist-sort button,.artist-sort select{padding-inline:7px;font-size:12px;gap:3px}
  .artist-layout-switch button .icon{display:none}
  .artist-sort{gap:5px}
  .artist-workbar{flex-wrap:wrap}
}
.artist-add-panel{padding:16px;border:1px solid var(--line);background:var(--surface);border-radius:10px;margin-top:18px}
.identity-choice span{overflow-wrap:anywhere;min-width:0}
.identity-results{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px;margin-top:12px}.identity-choice{justify-content:start;white-space:normal;text-align:left}.identity-choice img,.identity-confirm>img{width:48px;height:48px;border-radius:50%;object-fit:cover;flex:none}.identity-choice small{display:block;color:var(--muted);font-size:11px}.identity-confirm{display:flex;gap:15px;margin-top:18px}.identity-confirm h2{font-size:17px}.identity-confirm p{font-size:12px;color:var(--muted)}.identity-confirm button{margin-top:12px;display:flex}.identity-biography{white-space:pre-wrap;overflow-wrap:anywhere;margin:10px 0}.artist-last-check{font-size:11px;color:var(--muted);line-height:1.6;margin-top:9px}.artist-work{width:var(--artist-preview-width)}.artist-work-image{height:var(--artist-preview-height)}
.artists-list{container-type:inline-size}
.artist-source-check{grid-column:1/-1;font-size:12px;line-height:1.6;margin:10px 0 0;overflow-wrap:anywhere}
.artist-navigation-error{grid-column:1/-1;margin:10px 0 0}
.artists-list.row .artist-profile{grid-template-columns:250px minmax(0,1fr)}
@container(max-width:780px){.artists-list.row .artist-profile{display:block}.artists-list.row .artist-identity{border:0;padding:0}.artists-list.row .artist-workarea{margin-top:14px}}
@media(max-width:680px){.identity-confirm>div{min-width:0}.artist-recent-strip{gap:10px}.artist-profile{padding:20px}}
</style>
