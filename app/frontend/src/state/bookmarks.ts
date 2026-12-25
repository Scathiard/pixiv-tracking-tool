import { reactive } from 'vue'
import { api, write } from '../api'
import type { BookmarkState } from '../types'
import { acceptsBookmarkUpdate, nextBookmarkIntent } from './bookmarkRules'
import { requestId } from './requestId'

const states = reactive(new Map<number, BookmarkState>())
const lastRead = new Map<number, number>()
const polling = new Map<number, number>()
const pollFlights = new Map<number, AbortController>()
const pollKinds = new Map<number, 'write' | 'refresh'>()
const inFlight = reactive(new Set<number>())
const writing = reactive(new Map<number, number>())
const userOperations = new Set<string>()
export interface BookmarkMessage {text: string; kind: 'info' | 'error'}
const messageListeners = new Set<(message: BookmarkMessage) => void>()
export function onBookmarkMessage(listener: (message: BookmarkMessage) => void) {
  messageListeners.add(listener)
  return () => { messageListeners.delete(listener) }
}
function operationMessage(state: Incoming) {
  if (!state.operation_id || state.status === 'pending' || !userOperations.delete(state.operation_id)) return
  let message: BookmarkMessage | undefined
  if (state.status === 'failed' || state.status === 'unconfirmed') {
    message = {text: state.error || '收藏操作未完成，请重试', kind: 'error'}
  } else if (state.already_in_state || state.phase === 'already_in_state') {
    message = {text: state.desired ? '该作品在主站已在收藏中，已同步状态' : '该作品在主站已取消收藏，已同步状态', kind: 'info'}
  }
  if (message) for (const listener of messageListeners) listener(message)
}
const lastRefresh = new Map<number, number>()
let lastRemoteRefresh = 0, refreshTimer = 0, queuedRefresh = 0
let latestAccountEpoch = 0
type Incoming = Partial<BookmarkState> & {work_id?: number}

function isState(value: unknown): value is Incoming {
  return !!value && typeof value === 'object' && 'status' in value && 'version' in value
}
function unwrap(value: unknown): Incoming | null {
  if (isState(value)) return value
  if (value && typeof value === 'object') {
    const object = value as Record<string, unknown>
    if (isState(object.bookmark)) return object.bookmark
    if (isState(object.state)) return object.state
  }
  return null
}
export function bookmarkState(id: number) {
  const state = states.get(id)
  return state && writing.has(id) ? {...state, status: 'pending' as const, kind: 'write' as const} : state
}
export function bookmarkBusy(id: number) { return writing.has(id) || states.get(id)?.status === 'pending' }
export function bookmarkWriting(id: number) {
  const state = states.get(id)
  return writing.has(id) || state?.status === 'pending' && (state.kind === 'write' || typeof state.desired === 'boolean')
}
function trim() {
  if (states.size <= 600) return
  for (const [id, state] of states) {
    if (states.size <= 600) break
    if (state.status !== 'pending' && !inFlight.has(id) && !writing.has(id)) { states.delete(id); lastRead.delete(id); lastRefresh.delete(id) }
  }
}
export function ingestBookmark(id: number, incoming: unknown, schedulePolling = true) {
  const state = unwrap(incoming)
  if (!state) return states.get(id)
  const version = Number(state.version)
  if (!Number.isSafeInteger(version) || version < 0) return states.get(id)
  const accountEpoch = Number(state.account_epoch ?? 0)
  if (!Number.isSafeInteger(accountEpoch) || accountEpoch < 0) return states.get(id)
  const currentAccountId = typeof state.current_account_id === 'string' ? state.current_account_id : null
  if (accountEpoch < latestAccountEpoch) return states.get(id)
  if (accountEpoch > latestAccountEpoch) {
    latestAccountEpoch = accountEpoch
    userOperations.clear()
    lastRead.clear(); lastRefresh.clear()
    clearTimeout(refreshTimer); queuedRefresh = 0; lastRemoteRefresh = 0
    for (const [workId, previousState] of states) {
      stopPoll(workId)
      if (workId === id) continue
      states.set(workId, {...previousState, current_account_id: currentAccountId,
        account_epoch: accountEpoch, cached: true, operation_id: null, desired: null,
        status: previousState.fact_account_id === currentAccountId && previousState.verified ? 'confirmed' : 'unconfirmed'})
    }
  }
  const previous = states.get(id)
  operationMessage(state)
  if (!acceptsBookmarkUpdate(previous, {version, status: state.status || 'idle', operation_id: state.operation_id,
    account_epoch: accountEpoch, current_account_id: currentAccountId})) return previous
  const value = typeof state.value === 'boolean' ? state.value : null
  // A transport failure has no accepted operation ID. An older background GET
  // cannot prove that this write was never accepted; only a new readback or
  // the original operation's terminal result can clear the uncertainty.
  if (previous?.local_unknown && !previous.operation_id && accountEpoch === previous.account_epoch &&
      version <= previous.version) return previous
  const normalized: BookmarkState = {
    work_id: id, operation_id: typeof state.operation_id === 'string' ? state.operation_id : null,
    status: state.status || 'idle', desired: typeof state.desired === 'boolean' ? state.desired : null,
    value, confirmed_at: state.confirmed_at || null, error: state.error || null,
    version, cached: !!state.cached, verified: state.verified === true,
    fact_account_id: typeof state.fact_account_id === 'string' ? state.fact_account_id : null,
    current_account_id: currentAccountId, account_epoch: accountEpoch,
    kind: state.kind === 'write' || state.kind === 'refresh' ? state.kind : null,
    phase: state.phase, already_in_state: state.already_in_state === true,
    local_unknown: false,
  }
  states.delete(id); states.set(id, normalized); trim()
  if (normalized.status === 'pending' && normalized.operation_id) {
    if (schedulePolling) poll(id, normalized.operation_id, 0, normalized.kind === 'refresh' ? 'refresh' : 'write')
  }
  else stopPoll(id)
  return normalized
}
function stopPoll(id: number) {
  const timer = polling.get(id)
  if (timer !== undefined) clearTimeout(timer)
  polling.delete(id)
  pollKinds.delete(id)
  pollFlights.get(id)?.abort()
  pollFlights.delete(id)
}
function poll(id: number, operationId: string, attempt = 0, kind: 'write' | 'refresh' = states.get(id)?.kind === 'refresh' ? 'refresh' : 'write') {
  if (polling.has(id) || pollFlights.has(id) || document.hidden) return
  pollKinds.set(id, kind)
  const timer = window.setTimeout(async () => {
    polling.delete(id)
    const controller = new AbortController()
    pollFlights.set(id, controller)
    let retry = false
    try {
      const response = await api<unknown>(`/api/bookmark-operations/${encodeURIComponent(operationId)}`, {signal: controller.signal})
      const current = states.get(id)
      if (controller.signal.aborted || current?.operation_id !== operationId) return
      const state = ingestBookmark(id, response, false)
      retry = state?.status === 'pending'
    } catch (failure) {
      if (controller.signal.aborted) return
      const current = states.get(id)
      if (current?.operation_id === operationId && current.status === 'pending') {
        if (attempt >= 8) {
          markUnknown(id, '暂时无法读取收藏结果，请稍后重试')
          operationMessage({...current, status: 'unconfirmed', error: '暂时无法读取收藏结果，请稍后重试'})
        }
        else states.set(id, {...current, error: failure instanceof Error ? `${failure.message}；稍后继续核对` : '收藏状态暂时无法读取，稍后继续核对'})
      }
      retry = attempt < 8 && states.get(id)?.operation_id === operationId
    } finally {
      if (pollFlights.get(id) === controller) pollFlights.delete(id)
      if (retry && !controller.signal.aborted) poll(id, operationId, attempt + 1, kind)
      else if (!retry && !polling.has(id) && pollKinds.get(id) === kind) pollKinds.delete(id)
    }
  }, Math.min(5000, 250 + attempt * 450))
  polling.set(id, timer)
}
function markUnknown(id: number, error: string, missingReceipt = false) {
  const current = states.get(id)
  if (!current) return
  const state: BookmarkState = {...current, status: 'unconfirmed', local_unknown: true,
    cached: current.value !== null, error, ...(missingReceipt ? {operation_id: null} : {})}
  states.set(id, state)
}
export async function readBookmark(id: number, force = false) {
  if (inFlight.has(id) || (!force && Date.now() - (lastRead.get(id) || 0) < 45000)) return states.get(id)
  lastRead.set(id, Date.now())
  inFlight.add(id)
  try { return ingestBookmark(id, await api<unknown>(`/api/works/${id}/bookmark`)) }
  finally { inFlight.delete(id) }
}
export async function syncBookmark(id: number, automatic = false) {
  if (inFlight.has(id)) {
    if (automatic) return states.get(id) ?? null
    throw new Error('正在核对收藏状态，请稍后再试')
  }
  lastRead.set(id, Date.now())
  inFlight.add(id)
  try { return ingestBookmark(id, await write<unknown>(`/api/works/${id}/bookmark/refresh${automatic ? '?automatic=1' : ''}`, {})) }
  finally { inFlight.delete(id) }
}
export function refreshBookmark(id: number) {
  clearTimeout(refreshTimer); queuedRefresh = 0
  if (Date.now() - (lastRefresh.get(id) || 0) < 10000) return
  queuedRefresh = id
  clearTimeout(refreshTimer)
  const delay = 150
  refreshTimer = window.setTimeout(() => {
    const current = queuedRefresh
    queuedRefresh = 0
    lastRemoteRefresh = Date.now(); lastRefresh.set(current, lastRemoteRefresh)
    void syncBookmark(current, true).catch(() => undefined)
  }, delay)
}
export function cancelBookmarkRefresh() {
  clearTimeout(refreshTimer); queuedRefresh = 0
  for (const [id, kind] of [...pollKinds]) {
    if (kind === 'refresh') stopPoll(id)
  }
}
export function syncRecentBookmarks() { return write('/api/bookmarks/sync-recent', {}) }
export async function addBookmark(id: number) {
  return toggleBookmark(id, true)
}
export async function toggleBookmark(id: number, explicitDesired?: boolean) {
  const state = states.get(id)
  const desired = explicitDesired ?? nextBookmarkIntent(state)
  const identity = requestId()
  const accountEpoch = state?.account_epoch
  const account = state?.current_account_id
  writing.set(id, (writing.get(id) || 0) + 1)
  try {
    // The target, account and request ID are captured before awaiting anything.
    // Background reads cannot change this intent or masquerade as its receipt.
    const response = await write<unknown>(`/api/works/${id}/bookmark`, {
        desired, request_id: identity, expected_account_id: account,
      })
    const receipt = unwrap(response)
    const result = ingestBookmark(id, response)
    if (receipt?.operation_id && receipt.account_epoch === latestAccountEpoch) {
      userOperations.add(receipt.operation_id)
      operationMessage(receipt)
    }
    if (result?.status === 'pending' && result.operation_id) poll(id, result.operation_id)
    return result
  } catch (failure) {
    const current = states.get(id)
    if (current && current.account_epoch === accountEpoch && current.current_account_id === account && current.version <= (state?.version || 0)) {
      markUnknown(id, '收藏请求未能确认，请稍后重试', true)
      // Error reporting must not wait for a second network request.
      void readBookmark(id, true).catch(() => undefined)
    }
    throw failure
  } finally {
    const remaining = (writing.get(id) || 1) - 1
    if (remaining) writing.set(id, remaining); else writing.delete(id)
  }
}
export function resumeBookmarkPolling() {
  for (const [id, state] of states) if ((state.status === 'pending' || state.local_unknown) && state.operation_id) poll(id, state.operation_id)
}
