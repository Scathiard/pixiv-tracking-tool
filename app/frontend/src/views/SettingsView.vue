<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api, write } from '../api'
import { ReadLifecycle } from '../interaction'
import { tagOrderPreference } from '../state/tagOrder'
import type { IssueCounts } from '../types'
import UpdateCard from '../components/UpdateCard.vue'
import Icon from '../components/Icon.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import SettingTooltip from '../components/SettingTooltip.vue'
import { readerHand } from '../state/handMode'
import { DEFAULT_UNDERLAY_DELAY_MS, MAX_UNDERLAY_DELAY_MS, underlayDelayPreference } from '../state/readerMedia'
import { builtinScopes, type BuiltinScope } from '../state/savedScopes'
defineProps<{issueCounts: IssueCounts | null; galleryMode: string; hiddenBuiltins: BuiltinScope[] | null; savingBuiltins: boolean}>()
interface Settings {
  autostart?: {supported: boolean; enabled: boolean; executable: string; reason: string}
  login: {status: 'logged_in' | 'offline' | 'pending'; account_id: string | null}
  automatic_paused: boolean; current_port: number; next_port: number; data_root: string
  check_interval_minutes: number; next_check_at?: string | null; lan_urls?: string[]
  version?: string; build?: string
}
interface Statistics {
  calculated_at: string
  stats: {artists: number; works: number; downloaded_pages: number; registered_originals?: number; verified_originals?: number; missing_originals?: number; unverified_originals?: number}
}
const emit = defineEmits<{issues: []; builtin: [id: BuiltinScope, hidden: boolean]; task: [kind: string, workId?: number]; theme: [theme: 'dark' | 'light', event: MouseEvent]; galleryMode: [value: string]; message: [text: string, isError?: boolean]}>()
const settings = ref<Settings | null>(null), loading = ref(true), error = ref(''), port = ref(''), pendingPath = ref(''), busy = ref(false)
const interval = ref(''), intervalUnit = ref<'minutes' | 'hours'>('minutes')

const {value: handMode, set: setHandMode} = readerHand
const theme = ref<'dark' | 'light'>('dark')
const tagOrder = ref(tagOrderPreference.get())
const underlayDelay = ref(String(underlayDelayPreference.get()))
function changeTagOrder(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  if (!tagOrderPreference.set(value)) emit('message', '标签排序已切换；浏览器未允许保存，刷新后可能恢复默认。', true)
  tagOrder.value = tagOrderPreference.get()
}
function saveUnderlayDelay() {
  const trimmed = underlayDelay.value.trim()
  const raw = trimmed === '' ? NaN : Number(trimmed)
  if (!Number.isInteger(raw) || raw < 0 || raw > MAX_UNDERLAY_DELAY_MS) {
    emit('message', `请输入 0 到 ${MAX_UNDERLAY_DELAY_MS} 之间的整数毫秒（默认 ${DEFAULT_UNDERLAY_DELAY_MS}）`, true)
    return
  }
  const saved = underlayDelayPreference.set(raw)
  underlayDelay.value = String(underlayDelayPreference.get())
  emit('message', saved ? `缩略图垫底延迟已设为 ${underlayDelay.value} ms` : '延迟已生效；浏览器未允许保存，刷新后将恢复默认。', !saved)
}
interface AuthStatus {logged_in: boolean; login_url: string | null; login_error: string | null}
interface Logs {lines: string[]; truncated: boolean; details_complete: boolean; next_cursor: string | null}
const auth = ref<AuthStatus | null>(null), authError = ref('')
const oauthCode = ref(''), confirmPath = ref(false)
const logsOpen = ref(false), logsLoading = ref(false), logsError = ref(''), logs = ref<Logs | null>(null)
const statistics = ref<Statistics | null>(null), statsLoading = ref(false), statsError = ref('')
const settingsReads = new ReadLifecycle(), logReads = new ReadLifecycle(), statusReads = new ReadLifecycle(), statsReads = new ReadLifecycle(), autostartReads = new ReadLifecycle()
let retryLogContinuation = false
let statusTimer = 0, stopped = false
function loadLogs(continuation = false) {
  if (stopped || !logsOpen.value) return Promise.resolve()
  const cursor = continuation ? logs.value?.next_cursor : null
  if (continuation && !cursor) return Promise.resolve()
  const previous = logs.value
  retryLogContinuation = continuation
  logsLoading.value = true
  logsError.value = ''
  return logReads.run(`logs:${cursor || 'initial'}`, signal => api<Logs>(cursor ? `/api/logs?cursor=${encodeURIComponent(cursor)}` : '/api/logs', {signal}), value => {
    logs.value = cursor && previous ? {...value, lines: [...previous.lines, ...value.lines], truncated: previous.truncated || value.truncated} : value
  }, failure => { logsError.value = failure instanceof Error ? failure.message : '处理日志暂时无法读取' }, () => { logsLoading.value = false })
}
function toggleLogs() {
  logsOpen.value = !logsOpen.value
  if (logsOpen.value && !logs.value) void loadLogs()
  else if (!logsOpen.value) { logReads.cancel(); logsLoading.value = false; logsError.value = '' }
}
function load() {
  if (stopped) return Promise.resolve()
  loading.value = true
  return settingsReads.run('settings', signal => api<Settings>('/api/settings', {signal}), value => {
    settings.value = value; port.value = String(value.next_port); interval.value = String(value.check_interval_minutes); intervalUnit.value = 'minutes'; error.value = ''
  }, failure => { error.value = failure instanceof Error ? failure.message : '设置暂时无法读取' }, () => { loading.value = false })
}
function loadStats(refresh = false) {
  if (stopped || statsLoading.value) return Promise.resolve()
  statsLoading.value = true
  statsError.value = ''
  return statsReads.run('statistics', signal => api<Statistics>(`/api/settings/stats${refresh ? '?refresh=true' : ''}`, {signal}), value => {
    statistics.value = value
  }, failure => { statsError.value = failure instanceof Error ? failure.message : '统计暂时无法读取' }, () => { statsLoading.value = false })
}
function beginSettingsWrite() { settingsReads.cancel(); autostartReads.cancel(); loading.value = false; busy.value = true }
function applySettings(value: Settings) {
  settingsReads.cancel()
  if (!stopped) { settings.value = value; loading.value = false }
}
async function pause() {
  if (!settings.value) return
  beginSettingsWrite()
  try { const value = await write<Settings>('/api/settings', {automatic_paused: !settings.value.automatic_paused}, 'PATCH'); applySettings(value); if (!stopped) emit('message', value.automatic_paused ? '后续自动检查已暂停' : '已恢复自动检查') }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '设置未能保存', true) }
  finally { busy.value = false }
}
function refreshAutostart() {
  if (stopped || busy.value || !settings.value || document.hidden) return
  void autostartReads.run('autostart', signal => api<Settings>('/api/settings', {signal}), value => {
    if (settings.value) settings.value.autostart = value.autostart
  }, () => { /* Keep the last confirmed setting; the next existing status tick retries. */ })
}
async function toggleAutostart() {
  if (!settings.value?.autostart?.supported || busy.value) return
  const enabled = !settings.value.autostart.enabled
  beginSettingsWrite()
  try {
    const value = await write<Settings>('/api/settings', {autostart: enabled}, 'PATCH')
    applySettings(value)
    if (!stopped) emit('message', enabled ? '已启用开机自启动' : '已关闭开机自启动')
  } catch (failure) { emit('message', failure instanceof Error ? failure.message : '开机自启动设置未能保存', true) }
  finally { busy.value = false }
}
async function savePort() {
  const next = Number(port.value)
  if (!Number.isInteger(next) || next < 1024 || next > 65535) { error.value = '请输入 1024 到 65535 之间的端口号'; emit('message', error.value, true); return }
  beginSettingsWrite()
  try { const value = await write<Settings>('/api/settings', {port: next}, 'PATCH'); applySettings(value); if (!stopped) { error.value = ''; emit('message', `端口 ${next} 已保存，重启后生效`) } }
  catch (failure) { error.value = failure instanceof Error ? failure.message : '端口未能保存' }
  finally { busy.value = false }
}
async function saveInterval() {
  const minutes = Number(interval.value) * (intervalUnit.value === 'hours' ? 60 : 1)
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 43200) { emit('message', '请输入 1 到 43200 分钟（最多 720 小时）的周期', true); return }
  beginSettingsWrite()
  try { const value = await write<Settings>('/api/settings', {check_interval_minutes: minutes}, 'PATCH'); applySettings(value); if (!stopped) emit('message', '周期已保存，从现在重新计时；当前任务及暂停设置保持原状') }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '周期未能保存，原周期保持不变', true) }
  finally { busy.value = false }
}
async function copyAddress(value: string) {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(value)
    else { const input = document.createElement('textarea'); input.value = value; document.body.append(input); input.select(); const copied = document.execCommand('copy'); input.remove(); if (!copied) throw new Error('请长按地址手动复制') }
    emit('message', '手机访问地址已复制')
  } catch { emit('message', '复制不可用，请选择地址手动复制', true) }
}
function nextCheck(value?: string | null) { return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '保存周期后显示' }
async function login() {
  busy.value = true
  try { await api('/api/login', {method: 'POST'}); emit('message', '已开始连接 Pixiv，可继续使用本地图库'); await pollStatus(); await load() }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '无法开始登录', true) }
  finally { busy.value = false }
}
async function submitCode() {
  if (!oauthCode.value.trim()) return
  busy.value = true
  try { await write('/api/submit-code', {code: oauthCode.value.trim()}); oauthCode.value = ''; emit('message', '已提交授权回调，正在确认登录'); await pollStatus() }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '授权回调未能提交', true) }
  finally { busy.value = false }
}
function pollStatus() {
  if (stopped) return Promise.resolve()
  clearTimeout(statusTimer)
  return statusReads.run('status', signal => api<AuthStatus>('/api/status', {signal}), value => {
    const previous = auth.value?.logged_in
    auth.value = value; authError.value = ''
    if (value.logged_in && !previous && !busy.value) void load()
  }, failure => { authError.value = failure instanceof Error ? failure.message : '连接状态暂时无法读取' }, () => {
    refreshAutostart()
    if (!stopped) statusTimer = window.setTimeout(pollStatus, 3000)
  })
}
async function browsePath() {
  try { const result = await api<{path: string}>('/settings/browse-path', {method: 'POST'}); if (result.path) pendingPath.value = result.path }
  catch (failure) { emit('message', failure instanceof Error ? failure.message : '未能打开目录选择器', true) }
}
async function changePath() {
  if (!pendingPath.value || pendingPath.value === settings.value?.data_root) return
  confirmPath.value = false
  busy.value = true
  try {
    const body = new URLSearchParams({new_path: pendingPath.value})
    const result = await api<{message?: string}>('/settings/change-path', {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body})
    emit('message', result.message || '数据目录已更新'); pendingPath.value = ''; statsReads.cancel(); statsLoading.value = false; statistics.value = null; await load(); void loadStats(true)
  } catch (failure) { emit('message', failure instanceof Error ? failure.message : '数据目录未能更新', true) }
  finally { busy.value = false }
}
onMounted(() => { theme.value = document.body.dataset.theme === 'light' ? 'light' : 'dark'; void load(); void loadStats(); void pollStatus(); window.addEventListener('focus', refreshAutostart); document.addEventListener('visibilitychange', refreshAutostart) })
onBeforeUnmount(() => { stopped = true; clearTimeout(statusTimer); settingsReads.dispose(); logReads.dispose(); statusReads.dispose(); statsReads.dispose(); autostartReads.dispose(); window.removeEventListener('focus', refreshAutostart); document.removeEventListener('visibilitychange', refreshAutostart) })
</script>
<template>
  <section class="settings-page"><div class="settings-heading"><h1>设置</h1><p class="sublead">管理连接、自动检查和本地存储。</p></div>
    <p v-if="error" class="notice error" role="alert">{{ error }} <button @click="load">重试</button></p>
    <div v-if="loading && !settings" class="empty">正在读取设置…</div>
    <template v-if="settings">
      <h2 class="settings-section-title">账号与检查</h2>
      <div class="settings-card settings-stack"><div class="setting-top"><div><h3>Pixiv 连接<SettingTooltip label="Pixiv 连接" text="连接后可检查新作、下载和同步红心。断网或未登录时，已有图库仍可阅读。" /></h3><p>{{ settings.login.status === 'logged_in' || auth?.logged_in ? `已连接${settings.login.account_id ? ` · ${settings.login.account_id}` : ''}` : settings.login.status === 'pending' || auth?.login_url ? '登录进行中' : '离线，本地图库仍可阅读' }}</p></div><button v-if="settings.login.status !== 'logged_in' && !auth?.logged_in" :disabled="busy" @click="login">{{ auth?.login_url ? '重新连接' : '连接 Pixiv' }}</button></div><div v-if="auth?.login_url" class="auth-flow"><a class="softbtn" :href="auth.login_url" target="_blank" rel="noopener noreferrer">打开 Pixiv 授权页面 <Icon name="external" /></a><p>授权后复制浏览器中的 callback 地址，粘贴到下面完成登录。</p><form @submit.prevent="submitCode"><input v-model="oauthCode" type="text" autocomplete="off" spellcheck="false" aria-label="授权回调地址或 code" placeholder="粘贴 callback 地址或 code"><button class="primary" :disabled="busy || !oauthCode.trim()" type="submit">提交回调</button></form></div><p v-if="auth?.login_error" class="error">{{ auth.login_error }}</p><p v-if="authError" class="muted" role="status">连接状态暂不可得：{{ authError }}；稍后会继续核对。</p></div>
      <div class="settings-card settings-stack"><div class="setting-top"><div><h3>自动检查<SettingTooltip label="自动检查" text="暂停只影响后续批次。保存新周期后，从保存时刻重新计算下次检查时间。" /></h3><p>{{ settings.automatic_paused ? '后续自动检查已暂停；当前批次继续。' : `每 ${settings.check_interval_minutes} 分钟检查一次。` }}</p><p>下次计划：{{ nextCheck(settings.next_check_at) }}{{ settings.automatic_paused ? '（暂停期间不启动）' : '' }}</p></div><button :disabled="busy" :aria-pressed="settings.automatic_paused" @click="pause">{{ settings.automatic_paused ? '恢复自动检查' : '暂停自动检查' }}</button></div><form class="settings-controls interval-controls" @submit.prevent="saveInterval"><label>检查周期 <input v-model="interval" type="number" min="1" :max="intervalUnit === 'hours' ? 720 : 43200" aria-label="检查周期"></label><select v-model="intervalUnit" aria-label="检查周期单位"><option value="minutes">分钟</option><option value="hours">小时</option></select><button :disabled="busy" type="submit">保存周期</button></form></div>
      <div class="settings-card settings-stack"><div><h3>手动管理<SettingTooltip label="手动管理" text="核对当前本地图库的来源、资料、收藏和文件，补齐可取得的缺项。图库越大，处理时间越长。" /></h3><p>核对画师主页和作品来源，检查已有存档、更新资料与收藏状态，并补齐可取得的缺项；已存内容继续保留。</p></div><div class="settings-controls wrap"><button class="primary" @click="emit('task', 'reconcile')">检查并补齐图库</button></div></div>
      <div class="settings-card settings-stack">
        <div class="setting-top">
          <div><h3>异常管理<SettingTooltip label="异常管理" text="按作品缺项、来源状态与画师断联记录查看。已保留的残卷不计入待处理。" /></h3>
            <p v-if="issueCounts">待补齐缺项 {{ issueCounts.missing }} · 绝版残卷 {{ issueCounts.partial }} · 已保留 {{ issueCounts.partial_exempt }} · 已保全绝版 {{ issueCounts.preserved }} · 异常画师 {{ issueCounts.artists }}</p>
            <p v-else>前往工作台查看最新记录。</p>
          </div>
          <button @click="emit('issues')">前往异常管理工作台</button>
        </div>
      </div>
      <div class="settings-card settings-stack"><div class="setting-top"><div><h3>处理日志<SettingTooltip label="处理日志" text="显示后台任务及失败原因，可继续读取较早记录。" /></h3><p>查看最近的后台处理与失败原因，内容只读。</p></div><button :aria-expanded="logsOpen" @click="toggleLogs">{{ logsOpen ? '收起日志' : '查看日志' }}</button></div><div v-if="logsOpen" class="settings-log"><div class="settings-controls"><button :disabled="logsLoading" @click="loadLogs()">{{ logsLoading ? '正在读取…' : '刷新日志' }}</button></div><p v-if="logsError" class="error" role="alert">{{ logsError }} <button :disabled="logsLoading" @click="loadLogs(retryLogContinuation)">重试</button></p><p v-else-if="!logs && logsLoading" class="muted">正在读取处理日志…</p><template v-else-if="logs"><pre v-if="logs.lines.length">{{ logs.lines.join('\n') }}</pre><p v-else class="muted">暂无处理记录。</p><p v-if="logs.truncated" class="muted">仅显示最近任务的记录。</p><p v-if="!logs.details_complete" class="muted">详细记录尚未读完，可继续读取。</p><button v-if="logs.next_cursor" :disabled="logsLoading" @click="loadLogs(true)">{{ logsLoading ? '正在读取…' : '继续读取' }}</button></template></div></div>
      <h2 class="settings-section-title">日常运行</h2>
      <div class="settings-card"><div><h3>开机自启动<SettingTooltip label="开机自启动" text="仅正式打包的 Windows EXE 支持。开启后，登录 Windows 即启动当前程序路径。" /></h3><p>{{ settings.autostart?.reason || '登录 Windows 后自动启动当前 PixivTracker。' }}</p></div><button role="switch" aria-label="开机自启动" :aria-checked="!!settings.autostart?.enabled" :disabled="busy || !settings.autostart?.supported" @click="toggleAutostart">{{ settings.autostart?.enabled ? '已开启' : '已关闭' }}</button></div>
      <UpdateCard @message="(text, isError) => emit('message', text, isError)" />
      <h2 class="settings-section-title">本地存储</h2>
      <div class="settings-card settings-stack"><div class="setting-top"><div><h3>图库位置<SettingTooltip label="图库位置" text="选择框在运行程序的 Windows 电脑上打开。确认迁移后，程序复制并核验图库，再切换到新目录。" /></h3><p v-if="statistics">{{ statistics.stats.artists }} 位画师 · {{ statistics.stats.works }} 件作品 · {{ statistics.stats.registered_originals ?? statistics.stats.downloaded_pages }} 项原件已登记</p><p v-else class="muted">{{ statsLoading ? '正在统计图库…，其他设置可正常使用。' : '尚未取得图库统计。' }}</p></div><button :disabled="statsLoading" @click="loadStats(true)">{{ statsLoading ? '正在统计…' : '刷新统计' }}</button></div><template v-if="statistics"><p class="stats-detail">原件已核验 {{ statistics.stats.verified_originals ?? statistics.stats.downloaded_pages }} 项 · 缺失 {{ statistics.stats.missing_originals ?? 0 }} 项 · 待核验 {{ statistics.stats.unverified_originals ?? 0 }} 项</p><p class="stats-detail">统计更新于 {{ nextCheck(statistics.calculated_at) }}；显示该时刻的统计，可手动刷新。</p></template><p v-if="statsError" class="error" role="alert">统计读取失败：{{ statsError }}{{ statistics ? '；保留上次统计。' : '；不影响设置保存。' }}</p><p class="stats-detail">统计当前默认版本：登记表示已有本地路径；核验表示文件已经检查。历史版本和动图预览不重复计数。</p><div class="path-display">{{ settings.data_root }}</div><div class="settings-controls"><button @click="browsePath"><Icon name="folder" />选择目录</button><span v-if="pendingPath" class="muted">{{ pendingPath }}</span><button v-if="pendingPath" :disabled="busy" @click="confirmPath = true">迁移到这里</button></div></div>
      <div class="settings-card"><div><h3>访问端口<SettingTooltip label="访问端口" text="保存的是下次启动的端口。重启前继续使用当前端口，重启后用新地址访问。" /></h3><p>当前使用 {{ settings.current_port }}；修改后重启程序才会生效。</p></div><div class="settings-controls"><input v-model="port" type="number" min="1024" max="65535" aria-label="下次启动端口"><button :disabled="busy" @click="savePort">保存端口</button></div></div>
      <div class="settings-card settings-stack"><div><h3>手机访问<SettingTooltip label="手机访问" text="在手机浏览器打开这里的地址。连接同一局域网后即可阅览本地图库。" /></h3><p>电脑和手机连接同一局域网，在手机浏览器打开以下当前端口地址。</p></div><div v-for="address in settings.lan_urls || []" :key="address" class="lan-address"><a :href="address">{{ address }}</a><button @click="copyAddress(address)">复制地址</button></div><p v-if="!settings.lan_urls?.length">暂未发现可用局域网地址，请检查电脑的网络连接。</p></div>
      <h2 class="settings-section-title">界面</h2>
      <div class="settings-card">
        <div><h3>侧栏内置范围<SettingTooltip label="侧栏内置范围" text="只改变侧栏入口，作品和收藏不受影响。其他设备刷新后生效。" /></h3>
          <p>点亮要显示的范围。「全部作品」始终保留。</p></div>
        <div class="theme-choices" role="group" aria-label="侧栏内置范围">
          <button v-for="item in builtinScopes" :key="item.id" type="button" :disabled="!hiddenBuiltins || savingBuiltins"
            :class="{active: !hiddenBuiltins?.includes(item.id)}" :aria-pressed="!hiddenBuiltins?.includes(item.id)"
            @click="emit('builtin', item.id, !hiddenBuiltins?.includes(item.id))">{{ item.name }}</button>
        </div>
      </div>
      <div class="settings-card"><div><h3>筛选标签排序<SettingTooltip label="筛选标签排序" text="决定筛选框里的标签排列方式，保存在当前浏览器。" /></h3><p>按本地作品数量或标签名称排列，偏好保存在当前浏览器。</p></div><select :value="tagOrder" aria-label="筛选标签排序" @change="changeTagOrder"><option value="count">按作品量从多到少</option><option value="name">按标签名称</option></select></div>
      <div class="settings-card"><div><h3>图库浏览方式<SettingTooltip label="图库浏览方式" text="连续滚动按需读取后续作品，页码模式支持跳页。偏好保存在当前浏览器。" /></h3><p>连续滚动会按需读取作品；页码模式可直接跳页。</p></div><select :value="galleryMode" aria-label="图库浏览方式" @change="emit('galleryMode', ($event.target as HTMLSelectElement).value)"><option value="scroll">连续滚动</option><option value="50">50 件 / 页</option><option value="100">100 件 / 页</option><option value="200">200 件 / 页</option><option value="500">500 件 / 页</option></select></div>
      <div class="settings-card"><div><h3>外观<SettingTooltip label="外观" text="深色和浅色只改变当前浏览器的显示。" /></h3><p>选择适合当前环境的阅读配色。</p></div><div class="theme-choices"><button :class="{active: theme === 'dark'}" :aria-pressed="theme === 'dark'" @click="theme = 'dark'; emit('theme', 'dark', $event)">深色</button><button :class="{active: theme === 'light'}" :aria-pressed="theme === 'light'" @click="theme = 'light'; emit('theme', 'light', $event)">浅色</button></div></div>
      <div class="settings-card">
        <div>
          <h3>阅览操作侧<SettingTooltip label="阅览操作侧" text="调整普通详情和流式阅览底栏里收藏与评分的位置，保留上一件在左、下一件在右。当前浏览器立即生效。" /></h3>
          <p>把收藏、评分等常用控件放在顺手的一侧。</p>
        </div>
        <div class="theme-choices" role="group" aria-label="阅览操作侧">
          <button type="button" :class="{active: handMode === 'left'}" :aria-pressed="handMode === 'left'" @click="setHandMode('left')">左手</button>
          <button type="button" :class="{active: handMode === 'right'}" :aria-pressed="handMode === 'right'" @click="setHandMode('right')">右手</button>
        </div>
      </div>
      <div class="settings-card">
        <div>
          <h3>原图慢载垫底延迟<SettingTooltip label="原图慢载垫底延迟" text="打开大图超过设定毫秒仍未载入时，才显示同页缩略图垫底，本地秒开不闪烁。默认 300 毫秒，设为 0 则立即垫底，保存在当前浏览器。" /></h3>
          <p>原图在设定时间内未载入时再显示模糊缩略图垫底（默认 {{ DEFAULT_UNDERLAY_DELAY_MS }} 毫秒）。</p>
        </div>
        <form class="settings-controls" @submit.prevent="saveUnderlayDelay">
          <input v-model="underlayDelay" type="number" min="0" :max="MAX_UNDERLAY_DELAY_MS" step="50" aria-label="原图慢载垫底延迟（毫秒）">
          <span class="muted">ms</span>
          <button type="submit">保存</button>
        </form>
      </div>
      <p v-if="settings.version" class="settings-version muted">版本 {{ settings.version }}<template v-if="settings.build"> · 内部构建 {{ settings.build }}</template></p>
    </template>
    <ConfirmDialog v-if="confirmPath" title="迁移本地图库" :description="`将图库从 ${settings?.data_root} 迁移到 ${pendingPath}。现有文件会移动到新位置，请确认当前没有运行中的任务。`" action="开始迁移" @cancel="confirmPath = false" @confirm="changePath" />
  </section>
</template>

<style scoped>
.interval-controls{flex-wrap:wrap;margin-top:14px}.interval-controls label{display:flex;align-items:center;gap:8px;font-size:12px}.interval-controls select{width:80px}.stats-detail{margin-top:8px}.lan-address{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:12px}.lan-address a{overflow-wrap:anywhere;font-size:13px}.lan-address button{font-size:12px}
</style>
