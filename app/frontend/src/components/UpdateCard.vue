<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, write } from '../api'
import {
  formatBytes,
  formatPercent,
  shortSha256,
  shouldPollUpdate,
  UPDATE_INTERVAL_OPTIONS,
  type UpdateChannel,
  type UpdateStatus,
} from '../state/appUpdate'
import SettingTooltip from './SettingTooltip.vue'
import ConfirmDialog from './ConfirmDialog.vue'
import Icon from './Icon.vue'

const emit = defineEmits<{ message: [text: string, isError?: boolean] }>()

const status = ref<UpdateStatus | null>(null)
const busy = ref(false)
const confirmApply = ref(false)
const notesExpanded = ref(false)
const intervalOption = ref(24)

let pollTimer = 0
let reconnectTimer = 0
let unmounted = false

const isPresetInterval = computed(() =>
  UPDATE_INTERVAL_OPTIONS.some(opt => opt.hours === (status.value?.config.check_interval_hours ?? 24)),
)
const progressPercent = computed(() => {
  if (!status.value) return 0
  return formatPercent(status.value.progress.downloaded_bytes, status.value.progress.total_bytes)
})
const releaseNotesPreview = computed(() => {
  const body = status.value?.release?.body?.trim() || ''
  return body || '该版本未填写更新说明。'
})

function clearTimers() {
  clearTimeout(pollTimer)
  clearTimeout(reconnectTimer)
  pollTimer = 0
  reconnectTimer = 0
}

function scheduleProgressPoll() {
  clearTimeout(pollTimer)
  if (unmounted || !status.value || !shouldPollUpdate(status.value.state)) return
  pollTimer = window.setTimeout(() => {
    void refreshStatus()
  }, 450)
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer)
  const startedAt = Date.now()
  const probe = async () => {
    if (unmounted || Date.now() - startedAt > 45000) return
    try {
      const response = await fetch('/api/settings', { cache: 'no-store' })
      if (response.ok) {
        window.location.reload()
        return
      }
    } catch {
      // Old instance is shutting down or new instance is still booting.
    }
    if (!unmounted) reconnectTimer = window.setTimeout(() => void probe(), 700)
  }
  reconnectTimer = window.setTimeout(() => void probe(), 900)
}

function applySnapshot(next: UpdateStatus) {
  status.value = next
  intervalOption.value = next.config.check_interval_hours
  if (next.state === 'applying') {
    clearTimeout(pollTimer)
    scheduleReconnect()
  } else {
    scheduleProgressPoll()
  }
}

async function refreshStatus() {
  if (unmounted) return
  try {
    const next = await api<UpdateStatus>('/api/update')
    if (!unmounted) applySnapshot(next)
  } catch (failure) {
    if (!unmounted && !status.value) {
      emit('message', failure instanceof Error ? failure.message : '无法读取应用更新状态', true)
    }
  }
}

async function saveConfig(patch: Partial<{ auto_check: boolean; check_interval_hours: number; channel: UpdateChannel }>) {
  if (busy.value) return
  busy.value = true
  try {
    const next = await write<UpdateStatus>('/api/update/config', patch, 'PATCH')
    applySnapshot(next)
    if (patch.channel) {
      emit('message', patch.channel === 'test' ? '已切换至测试版更新通道（含 Pre-release）' : '已切换至稳定版更新通道')
    } else if (patch.auto_check !== undefined) {
      emit('message', patch.auto_check ? '已开启定时检查更新（仅提示，不自动下载）' : '已关闭自动检查更新')
    } else if (patch.check_interval_hours !== undefined) {
      emit('message', '自动检查频率已保存')
    }
  } catch (failure) {
    emit('message', failure instanceof Error ? failure.message : '更新设置未能保存', true)
  } finally {
    busy.value = false
  }
}

async function checkNow() {
  if (busy.value) return
  busy.value = true
  notesExpanded.value = false
  try {
    const next = await write<UpdateStatus>('/api/update/check', {})
    applySnapshot(next)
    if (next.state === 'up_to_date') emit('message', '当前已是最新版本')
    else if (next.state === 'error' && next.error) emit('message', next.error, true)
  } catch (failure) {
    emit('message', failure instanceof Error ? failure.message : '检查更新失败', true)
  } finally {
    busy.value = false
  }
}

async function startDownload() {
  if (busy.value) return
  busy.value = true
  try {
    const next = await write<UpdateStatus>('/api/update/download', {})
    applySnapshot(next)
  } catch (failure) {
    emit('message', failure instanceof Error ? failure.message : '无法开始下载更新', true)
  } finally {
    busy.value = false
  }
}

async function cancelDownload() {
  try {
    const next = await write<UpdateStatus>('/api/update/cancel', {})
    applySnapshot(next)
    emit('message', '已取消下载更新')
  } catch (failure) {
    emit('message', failure instanceof Error ? failure.message : '取消下载失败', true)
  }
}

async function applyUpdate() {
  confirmApply.value = false
  busy.value = true
  try {
    const next = await write<UpdateStatus>('/api/update/apply', {})
    applySnapshot(next)
  } catch (failure) {
    emit('message', failure instanceof Error ? failure.message : '无法启动更新程序', true)
  } finally {
    busy.value = false
  }
}

async function dismissLastResult() {
  try {
    const next = await write<UpdateStatus>('/api/update/dismiss-result', {})
    applySnapshot(next)
  } catch {
    // Non-critical dismissal; ignore transient failures.
  }
}

function formatCheckedAt(raw: string | null | undefined): string {
  if (!raw) return '尚未检查'
  return new Date(raw).toLocaleString('zh-CN', { hour12: false })
}

onMounted(() => {
  void refreshStatus()
})

onBeforeUnmount(() => {
  unmounted = true
  clearTimers()
})
</script>

<template>
  <div class="settings-card settings-stack update-card">
    <div class="setting-top">
      <div>
        <h3>
          应用更新
          <SettingTooltip
            label="应用更新"
            text="默认关闭自动检查，可随时手动检查。下载完成后只做 SHA-256 强校验；确认安装时会先安全停止当前任务再启动新版，并把旧版本移入回收站，失败会自动还原旧版。"
          />
        </h3>
        <p v-if="status">
          当前版本 v{{ status.current_version }} · 上次检查：{{ formatCheckedAt(status.config.last_checked_at) }}
        </p>
        <p v-else class="muted">正在读取更新状态…</p>
      </div>
      <button
        type="button"
        :disabled="busy || !status || ['checking', 'downloading', 'verifying', 'applying'].includes(status.state)"
        @click="checkNow"
      >
        {{ status?.state === 'checking' ? '检查中…' : '检查更新' }}
      </button>
    </div>

    <template v-if="status">
      <div v-if="status.last_result" class="update-banner" :class="status.last_result.status" role="status">
        <div>
          <strong v-if="status.last_result.status === 'succeeded'">
            已更新至 v{{ status.last_result.to_version }}
          </strong>
          <strong v-else>
            {{ status.last_result.status === 'rolled_back' ? '更新失败，已自动回滚至原版本' : '未能完成更新安装' }}
          </strong>
          <p v-if="status.last_result.status === 'succeeded'">
            {{ status.last_result.note || (status.last_result.old_recycled ? '旧版本程序已移入 Windows 回收站。' : '更新已完成。') }}
          </p>
          <p v-else>
            {{ status.last_result.error || '请稍后重试或手动下载。' }}
            <a
              v-if="status.last_result.release_url"
              :href="status.last_result.release_url"
              target="_blank"
              rel="noopener noreferrer"
            >前往 GitHub 手动下载 <Icon name="external" /></a>
          </p>
        </div>
        <button type="button" class="quiet" aria-label="关闭更新结果提示" @click="dismissLastResult">
          <Icon name="close" />
        </button>
      </div>

      <div class="update-prefs">
        <label class="update-field">
          <span>更新通道</span>
          <select
            :value="status.config.channel"
            aria-label="更新通道"
            :disabled="busy || ['downloading', 'verifying', 'applying'].includes(status.state)"
            @change="saveConfig({ channel: ($event.target as HTMLSelectElement).value as UpdateChannel })"
          >
            <option value="stable">稳定版（推荐）</option>
            <option value="test">测试版（含 Pre-release）</option>
          </select>
        </label>

        <label class="update-field">
          <span>自动检查</span>
          <button
            type="button"
            role="switch"
            aria-label="自动检查更新"
            :aria-checked="status.config.auto_check"
            :disabled="busy"
            @click="saveConfig({ auto_check: !status.config.auto_check })"
          >
            {{ status.config.auto_check ? '已开启' : '已关闭' }}
          </button>
        </label>

        <label v-if="status.config.auto_check" class="update-field">
          <span>检查频率</span>
          <select
            :value="intervalOption"
            aria-label="自动检查频率"
            :disabled="busy"
            @change="saveConfig({ check_interval_hours: Number(($event.target as HTMLSelectElement).value) })"
          >
            <option v-if="!isPresetInterval" :value="status.config.check_interval_hours">
              每 {{ status.config.check_interval_hours }} 小时
            </option>
            <option v-for="opt in UPDATE_INTERVAL_OPTIONS" :key="opt.hours" :value="opt.hours">
              {{ opt.label }}
            </option>
          </select>
        </label>
      </div>

      <div v-if="status.state === 'up_to_date'" class="update-box">
        <p class="muted">
          当前已处于{{ status.config.channel === 'test' ? '测试版' : '稳定版' }}通道最新版本。
          <a :href="status.manual_releases_url" target="_blank" rel="noopener noreferrer">查看 Release 历史 <Icon name="external" /></a>
        </p>
      </div>

      <div v-else-if="status.release && ['available', 'downloading', 'verifying', 'ready', 'applying'].includes(status.state)" class="update-box">
        <div class="update-release-head">
          <strong>发现新版本 v{{ status.release.version }}</strong>
          <span v-if="status.release.prerelease" class="update-tag">测试版 Pre-release</span>
          <span class="muted">
            {{ status.release.asset_name }} · {{ formatBytes(status.release.asset_size) }} · SHA-256: {{ shortSha256(status.release.sha256) }}
          </span>
        </div>

        <div class="update-notes-toggle">
          <button type="button" class="text-link" @click="notesExpanded = !notesExpanded">
            {{ notesExpanded ? '收起更新说明' : '查看更新说明' }}
          </button>
          <a :href="status.release.html_url" target="_blank" rel="noopener noreferrer">
            GitHub 发布页 <Icon name="external" />
          </a>
        </div>
        <pre v-if="notesExpanded" class="update-notes">{{ releaseNotesPreview }}</pre>

        <div v-if="status.state === 'downloading' || status.state === 'verifying'" class="update-progress">
          <div class="update-track"><span :style="{ width: `${progressPercent}%` }" /></div>
          <div class="update-progress-row">
            <span>
              {{ status.state === 'verifying' ? '正在校验 SHA-256…' : `正在下载 ${formatBytes(status.progress.downloaded_bytes)} / ${formatBytes(status.progress.total_bytes)} (${progressPercent}%)` }}
            </span>
            <button v-if="status.state === 'downloading'" type="button" @click="cancelDownload">取消下载</button>
          </div>
        </div>

        <div v-else-if="status.state === 'applying'" class="update-applying" role="status">
          <strong>正在安全保存状态并重启至 v{{ status.release.version }}…</strong>
          <p class="muted">页面将在新版本就绪后自动刷新。</p>
        </div>

        <div v-else class="settings-controls wrap">
          <button
            v-if="status.state === 'available'"
            type="button"
            class="primary"
            :disabled="busy || !status.release.sha256"
            @click="startDownload"
          >
            {{ status.release.sha256 ? '下载更新' : '缺少 SHA-256，无法自动下载' }}
          </button>
          <button
            v-else-if="status.state === 'ready'"
            type="button"
            class="primary"
            :disabled="busy || !status.supported"
            @click="confirmApply = true"
          >
            立即重启并更新
          </button>
          <span v-if="!status.supported" class="muted">{{ status.unsupported_reason }}</span>
        </div>
      </div>

      <div v-else-if="status.state === 'error'" class="update-box error">
        <p>{{ status.error }}</p>
        <div class="settings-controls wrap">
          <button type="button" :disabled="busy" @click="checkNow">重试检查</button>
          <a :href="status.manual_releases_url" target="_blank" rel="noopener noreferrer">前往 GitHub 手动下载 <Icon name="external" /></a>
        </div>
      </div>
    </template>

    <ConfirmDialog
      v-if="confirmApply && status?.release"
      title="重启并应用更新"
      :description="`即将保存全部当前任务并关闭旧程序，把 ${status.release.asset_name} 安装到当前程序目录后自动重启；启动成功后会把旧版本 EXE 移入 Windows 回收站。整个过程不会改动本地图库与设置。`"
      action="立即重启更新"
      @cancel="confirmApply = false"
      @confirm="applyUpdate"
    />
  </div>
</template>

<style scoped>
.update-prefs {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 20px;
  align-items: center;
  margin-top: 14px;
}

.update-field {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--muted);
}

.update-field select {
  min-width: 150px;
}

.update-box {
  margin-top: 14px;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--line);
}

.update-box.error {
  border-color: color-mix(in srgb, var(--danger) 45%, var(--line));
}

.update-release-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}

.update-tag {
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--surface2);
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
}

.update-notes-toggle {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-top: 8px;
  font-size: 12px;
}

.update-notes-toggle a,
.update-box a,
.update-banner a {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.update-notes {
  margin-top: 10px;
  padding: 10px 12px;
  max-height: 220px;
  overflow: auto;
  border-radius: 6px;
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.update-progress {
  margin-top: 12px;
}

.update-track {
  height: 6px;
  border-radius: 999px;
  background: var(--surface2);
  overflow: hidden;
}

.update-track > span {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.2s ease;
}

.update-progress-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--muted);
}

.update-banner {
  margin-top: 14px;
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--bg);
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.update-banner.succeeded {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
}

.update-banner.rolled_back,
.update-banner.failed {
  border-color: color-mix(in srgb, var(--danger) 50%, var(--line));
}

.update-banner p {
  margin-top: 4px;
  font-size: 12px;
}

.update-notes-toggle a :deep(.icon),
.update-box a :deep(.icon),
.update-banner a :deep(.icon) {
  width: 13px;
  height: 13px;
}

.update-banner .quiet {
  flex: none;
  width: 32px;
  height: 32px;
  min-height: 32px;
  padding: 6px;
}

.update-applying {
  margin-top: 12px;
}
</style>
