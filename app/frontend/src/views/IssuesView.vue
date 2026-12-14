<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, url, write } from '../api'
import { LatestIntent } from '../interaction'
import { invalidateFilterCatalogue } from '../state/filterCatalogue'
import { observeCatalogueData } from '../state/catalogue'
import { confirmedDeleted, sourceInaccessible, type AvailabilityState, type IssueCounts, type IssueTab, type SourceStatusItem } from '../types'
import Icon from '../components/Icon.vue'

interface WorkIssue {
  kind: 'work'; id: number; title: string; artist_name: string; thumbnail: string | null
  availability: AvailabilityState | null; local: SourceStatusItem['local']; failure_reason: string | null
}
interface ArtistIssue {
  kind: 'artist'; id: number; name: string; avatar: string | null; mode: 'active' | 'paused' | 'stopped'
  availability: AvailabilityState | null; work_count: number; partial_count: number
  auto_pause_reason: string | null; consecutive_unavailable: number; note: string
}
interface Overview {
  counts: IssueCounts; items: (WorkIssue | ArtistIssue)[]; total: number; catalogue_revision: number
}
const tabs = {missing: '待补齐缺项', partial: '绝版残卷', preserved: '已保全绝版', artists: '异常画师'}
const LIMIT = 50
defineProps<{navigationPending: boolean; navigationError: string}>()
const emit = defineEmits<{counts: [value: IssueCounts]; message: [text: string, isError?: boolean]
  read: [id: number]; works: [id: number]; taskQueued: [id: string]; retryNavigation: []}>()
const tab = ref<IssueTab>('missing'), retained = ref(false), offset = ref(0)
const page = ref<HTMLElement | null>(null), data = ref<Overview | null>(null)
const selected = ref<number[]>([]), notes = ref<Record<number, string>>({})
const loading = ref(false), busy = ref(false), error = ref('')
const request = new LatestIntent()
const selectable = computed(() => tab.value === 'partial' || tab.value === 'missing')
const pageIds = computed(() => data.value?.items.map(item => item.id) ?? [])
let disposed = false

async function load() {
  if (disposed) return
  const ticket = request.begin()
  loading.value = true
  error.value = ''
  try {
    const result = await api<Overview>(url('/api/issues/overview', '', {
      tab: tab.value, include_exempt: Number(retained.value), offset: offset.value, limit: LIMIT,
    }), {signal: ticket.signal})
    if (!ticket.current()) return
    if (offset.value && offset.value >= result.total) {
      change(tab.value, retained.value, Math.floor(Math.max(0, result.total - 1) / LIMIT) * LIMIT)
      return
    }
    data.value = result
    selected.value = selected.value.filter(id => pageIds.value.includes(id))
    emit('counts', result.counts)
    observeCatalogueData(result.catalogue_revision)
  } catch (failure) {
    if (ticket.current()) error.value = failure instanceof Error ? failure.message : '异常清单暂时无法读取'
  } finally { if (ticket.current()) loading.value = false }
}
function change(next: IssueTab, kept = false, start = 0) {
  tab.value = next
  retained.value = kept
  offset.value = start
  selected.value = []
  data.value = null
  page.value?.scrollTo({top: 0})
  void load()
}
function source(value: AvailabilityState | null) {
  if (!sourceInaccessible(value)) return ''
  if (confirmedDeleted(value)) return '明确已删除'
  return value?.state === 'private' ? '当前不可访问 · 私密' : '当前不可访问'
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  try { await action() }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '操作未完成，请重试', true) }
  finally { busy.value = false }
}
function repair(ids: number[]) {
  if (!ids.length) return
  void run(async () => {
    const result = await write<{operation_id: string}>('/api/tasks', {kind: 'repair', work_ids: ids})
    selected.value = selected.value.filter(id => !ids.includes(id))
    emit('taskQueued', result.operation_id)
    emit('message', `已提交 ${ids.length} 件作品的核对与补齐任务`)
  })
}
function exempt(ids: number[]) {
  if (!ids.length) return
  const keep = !retained.value
  void run(async () => {
    const result = await write<{counts: IssueCounts}>('/api/issues/exempt', {work_ids: ids, exempt: keep})
    emit('counts', result.counts)
    emit('message', keep ? '已保留现有残卷，停止重复提醒' : '已恢复残卷提醒')
    await load()
  })
}
function saveNote(artist: ArtistIssue) {
  void run(async () => {
    const result = await write<{note: string}>(`/api/issues/artists/${artist.id}/note`, {note: notes.value[artist.id]}, 'PUT')
    delete notes.value[artist.id]
    artist.note = result.note
    emit('message', result.note ? '备注已保存' : '备注已清空')
    await load()
  })
}
function tracking(artist: ArtistIssue) {
  const mode = artist.mode === 'active' ? 'paused' : 'active'
  void run(async () => {
    await write(`/api/artists/${artist.id}/tracking`, {mode}, 'PATCH')
    invalidateFilterCatalogue('artists')
    emit('message', mode === 'active' ? '已恢复追踪' : '已暂停追踪')
    await load()
  })
}
function checkSource(id: number) {
  void run(async () => {
    const result = await api<{operation_id: string}>(`/api/artists/${id}/check-source`, {method: 'POST'})
    emit('taskQueued', result.operation_id)
    emit('message', '主页核对已提交')
  })
}
onMounted(load)
onBeforeUnmount(() => { disposed = true; request.cancel() })
defineExpose({load})
</script>
<template>
  <section ref="page" class="settings-page issues-page">
    <div class="settings-heading"><h1>异常管理</h1>
      <button :disabled="loading || busy" @click="load"><Icon name="refresh" />刷新</button>
    </div>
    <div class="settings-card settings-stack source-overview">
      <div class="source-overview-tabs" aria-label="异常分类">
        <button v-for="(label, key) in tabs" :key="key" :aria-pressed="tab === key" :class="{active: tab === key}"
          :disabled="busy" @click="change(key)">{{ label }} <span v-if="data">{{ data.counts[key] }}</span></button>
      </div>
      <label v-if="tab === 'partial'" class="filter-check">
        <input type="checkbox" :checked="retained" :disabled="busy" @change="change('partial', !retained)">
        查看已保留残卷 <span v-if="data">{{ data.counts.partial_exempt }}</span>
      </label>
      <p v-if="tab === 'preserved'" class="muted">必要原件已齐全。缺少的本地预览仍可在「待补齐缺项」重建。</p>
      <p v-if="navigationPending" role="status">正在打开作品…</p>
      <p v-if="navigationError" class="notice error" role="alert">{{ navigationError }} <button @click="emit('retryNavigation')">重试</button></p>
      <p v-if="error" class="notice error" role="alert">{{ error }} <button @click="load">重试</button></p>
      <p v-else-if="!data" class="muted" role="status">正在读取本地记录…</p>
      <p v-else-if="!data.total" class="empty">当前分类没有记录</p>
      <label v-if="selectable && pageIds.length" class="filter-check">
        <input type="checkbox" :disabled="busy" :checked="selected.length === pageIds.length"
          :indeterminate="!!selected.length && selected.length < pageIds.length"
          @change="selected = selected.length === pageIds.length ? [] : pageIds.slice()">全选本页
      </label>
      <div v-if="data" class="source-status-list" :aria-busy="loading">
        <article v-for="item in data.items" :key="item.kind + item.id" class="source-status-item" :data-source-id="item.id">
          <template v-if="item.kind === 'work'">
            <label v-if="selectable" class="issue-check"><input type="checkbox" :aria-label="'选择 ' + item.title"
              :disabled="busy" :value="item.id" v-model="selected"></label>
            <button class="issue-cover quiet" :aria-label="'打开 ' + item.title" @click="emit('read', item.id)">
              <img v-if="item.thumbnail" :src="item.thumbnail" loading="lazy" alt=""><Icon v-else name="book" />
            </button>
            <div class="source-status-copy">
              <button class="text-link issue-title" @click="emit('read', item.id)">{{ item.title }}</button>
              <p class="muted">{{ item.artist_name }}</p>
              <p v-if="source(item.availability)" class="source-status-fact">{{ source(item.availability) }}</p>
              <p v-if="tab === 'preserved'">必要原件已齐全</p>
              <p v-if="item.local.missing.length" class="source-local-status">缺少 {{ item.local.missing.map(part => part.label).join('、') }}</p>
              <p v-if="item.failure_reason && tab !== 'preserved'" class="muted">最近补齐记录 · {{ item.failure_reason }}</p>
              <div v-if="selectable" class="button-row">
                <button :disabled="busy" @click="repair([item.id])">{{ tab === 'missing' ? '重试' : '重新核对主站' }}</button>
                <button v-if="tab === 'partial'" :disabled="busy" @click="exempt([item.id])">{{ retained ? '取消保留，恢复提醒' : '保留现有残卷（停止重复提醒）' }}</button>
              </div>
            </div>
          </template>
          <template v-else>
            <img v-if="item.avatar" class="source-avatar" :src="item.avatar" loading="lazy" alt="">
            <span v-else class="source-avatar issue-placeholder"><Icon name="artists" /></span>
            <div class="source-status-copy">
              <button class="text-link issue-title" @click="emit('works', item.id)">{{ item.name }}</button>
              <p>{{ item.work_count }} 件本地作品 · {{ item.partial_count }} 件残卷 · {{ item.mode === 'active' ? '追踪中' : item.mode === 'paused' ? '已暂停' : '已停止' }}</p>
              <p>{{ source(item.availability) || '主页待核对' }}<template v-if="item.auto_pause_reason"> · {{ item.auto_pause_reason }}，已自动暂停</template>
                <template v-else-if="item.consecutive_unavailable"> · 连续 {{ item.consecutive_unavailable }} 轮断联</template>
              </p>
              <div class="button-row">
                <button :disabled="busy" @click="tracking(item)">{{ item.mode === 'active' ? '暂停追踪' : '恢复追踪' }}</button>
                <button :disabled="busy" @click="checkSource(item.id)">核对主站主页</button>
                <button @click="emit('works', item.id)">查看全部作品</button>
              </div>
              <label class="issue-note">本地备注
                <textarea maxlength="500" rows="2" :disabled="busy" :value="notes[item.id] ?? item.note"
                  @input="notes[item.id] = ($event.target as HTMLTextAreaElement).value"></textarea>
              </label>
              <button :disabled="busy || (notes[item.id] ?? item.note) === item.note" @click="saveNote(item)">保存备注</button>
            </div>
          </template>
        </article>
      </div>
      <nav v-if="data && data.total > LIMIT" class="source-pagination" aria-label="异常清单页码">
        <button :disabled="busy || loading || !offset" @click="change(tab, retained, offset - LIMIT)">上一页</button>
        <span>第 {{ offset / LIMIT + 1 }} / {{ Math.ceil(data.total / LIMIT) }} 页 · {{ data.total }} 项</span>
        <button :disabled="busy || loading || offset + LIMIT >= data.total" @click="change(tab, retained, offset + LIMIT)">下一页</button>
      </nav>
    </div>
    <div v-if="selectable && selected.length" class="settings-card button-row issue-batch">
      <span>已选 {{ selected.length }} 件</span>
      <button v-if="tab === 'partial'" :disabled="busy" @click="exempt(selected)">{{ retained ? '取消保留，恢复提醒' : '保留选中残卷' }}</button>
      <button class="primary" :disabled="busy" @click="repair(selected)">{{ tab === 'missing' ? '仅重试选中作品' : '重新核对主站' }}</button>
    </div>
  </section>
</template>
<style scoped>
.settings-heading{display:flex;justify-content:space-between;align-items:center}
.source-overview-tabs{margin-top:0;margin-bottom:12px}
.source-status-copy{flex:1}
.issue-title{font-weight:600;text-align:left;overflow-wrap:anywhere}
.issue-cover,.issue-placeholder{display:grid;place-items:center;flex:none;background:var(--surface2);color:var(--muted)}
.issue-cover{width:74px;height:74px;padding:0;overflow:hidden}
.issue-cover img{width:100%;height:100%;object-fit:cover}
.issue-check{display:flex;align-items:center;justify-content:center;width:30px;min-height:42px;align-self:flex-start;cursor:pointer}
.button-row{margin-top:10px}
.source-status-copy button,.issue-batch{font-size:13px}
.issue-note{display:grid;gap:6px;margin:12px 0 8px;font-size:12px}
.issue-note textarea{resize:vertical;width:100%}
.issue-batch{position:sticky;bottom:env(safe-area-inset-bottom,0px);justify-content:flex-end;align-items:center;box-shadow:0 -4px 18px var(--shadow);padding:10px 14px}
.issue-batch span{margin-right:auto}
@media(max-width:680px){
  .source-status-item{gap:8px}
  .issue-check{width:24px}
  .issue-cover{width:48px;height:48px}
  .source-status-copy button,.issue-batch button{font-size:12px;padding-inline:7px;white-space:normal}
  .issue-batch{display:flex;flex-wrap:wrap}
}
</style>
