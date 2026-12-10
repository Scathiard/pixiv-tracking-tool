export type UpdateChannel = 'stable' | 'test'

export type UpdateLifecycleState =
  | 'idle'
  | 'checking'
  | 'up_to_date'
  | 'available'
  | 'downloading'
  | 'verifying'
  | 'ready'
  | 'applying'
  | 'error'

export interface UpdateConfig {
  auto_check: boolean
  check_interval_hours: number
  channel: UpdateChannel
  last_checked_at: string | null
}

export interface UpdateRelease {
  tag: string
  version: string
  prerelease: boolean
  title: string
  body: string
  html_url: string
  published_at: string | null
  asset_name: string
  asset_url: string
  asset_size: number
  sha256: string | null
  has_update: boolean
}

export interface UpdateLastResult {
  status: 'succeeded' | 'rolled_back' | 'failed'
  from_version?: string
  to_version?: string
  failed_version?: string
  old_recycled?: boolean
  note?: string
  error?: string
  release_url?: string
  updated_at?: string
}

export interface UpdateStatus {
  current_version: string
  supported: boolean
  unsupported_reason: string
  config: UpdateConfig
  state: UpdateLifecycleState
  error: string
  release: UpdateRelease | null
  progress: {
    downloaded_bytes: number
    total_bytes: number
  }
  last_result: UpdateLastResult | null
  manual_releases_url: string
}

export const UPDATE_INTERVAL_OPTIONS = [
  { hours: 12, label: '每 12 小时' },
  { hours: 24, label: '每天' },
  { hours: 72, label: '每 3 天' },
  { hours: 168, label: '每周' },
] as const

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 MB'
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatPercent(downloaded: number, total: number): number {
  if (!Number.isFinite(downloaded) || !Number.isFinite(total) || total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((downloaded / total) * 100)))
}

export function shouldPollUpdate(state: UpdateLifecycleState): boolean {
  return state === 'checking' || state === 'downloading' || state === 'verifying'
}

export function shortSha256(sha: string | null | undefined): string {
  if (!sha) return '无校验值'
  return sha.length > 16 ? `${sha.slice(0, 8)}…${sha.slice(-8)}` : sha
}
