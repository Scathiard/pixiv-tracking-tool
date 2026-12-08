import { api, ApiReadError, preparePageDisplay, preparePageImage, url } from '../api.ts'
import { LatestIntent } from '../interaction.ts'
import {
  ORDINARY_OPENING_PAGES,
  OrdinaryReadingCache,
  ordinaryOpeningWindow,
  type CursorNeighbors,
  type OrdinaryTarget,
} from '../state/ordinaryReading.ts'
import { expiredReadingVisit, type ReadingOrder, type ReadingVisit } from '../state/reading.ts'
import type { Anchor, CursorGalleryBatch, Mode, PageBatch, PageData, PageLoader, WorkDetail } from '../types.ts'
import { isOlderCatalogue } from '../types.ts'
import type { Ref } from './galleryController.ts'

export interface ReaderBookmarkBridge {
  state: (id: number) => WorkDetail['bookmark'] | undefined
  ingest: (id: number, bookmark: WorkDetail['bookmark']) => void
  refresh: (id: number) => void
  cancelRefresh: () => void
  sync: (id: number) => Promise<unknown>
  add: (id: number) => Promise<unknown>
}

export interface ReaderControllerContext {
  mode: Ref<Mode>
  scope: Ref<string>
  section: Ref<'library' | 'artists' | 'settings'>
  pending: Ref<boolean>
  error: Ref<string>
  total: Ref<number>
  totalExact: Ref<boolean>
  cursorExpired: Ref<boolean>
  infoOpen: Ref<boolean>
  filterOpen: Ref<boolean>
  removePrompt: Ref<boolean>
  readingEnded: Ref<boolean>
  navigationPhase: Ref<string>
  galleryAnchor: Ref<number>
  readerReset: Ref<number>
  ordinaryIndex: Ref<number>
  desiredIndex: Ref<number>
  detailOrigin: Ref<'gallery' | 'feed' | 'artists'>
  ordinaryRankKnown: Ref<boolean>
  ordinaryRound: Ref<number>
  ordinaryCursor: Ref<string | null>
  ordinaryNeighbors: Ref<CursorNeighbors | null>
  readingOrder: Ref<ReadingOrder>
  readingVisit: Ref<ReadingVisit | null>
  currentWork: Ref<WorkDetail | null>
  infoWork: Ref<WorkDetail | null>
  activePage: Ref<PageData | null>
  initialAnchor: Ref<Anchor | null>
  currentAnchor: Ref<Anchor | null>
  ratingSaves: Ref<Set<number>>
  recentRatings: Ref<Map<number, number>>
  sessionKey: { readonly value: string }
  hasReadingVisit: () => boolean
  excludeFromReadingVisit: (id: number) => Promise<void>
  workPath: (id: number, revision?: string | null, offset?: number, limit?: number) => string
  workDetail: (id: number, revision: string | null | undefined, signal: AbortSignal, force?: boolean) => Promise<WorkDetail>
  invalidateWorkCache: (id?: number) => void
  observeCatalogueData: (revision: number | undefined) => void
  bookmarks: ReaderBookmarkBridge
  writeJson: <T>(path: string, body: unknown, method?: string) => Promise<T>
  beginNavigation: () => { signal: AbortSignal; current: () => boolean }
  beginStatusRequest: () => { signal: AbortSignal; current: () => boolean }
  setFailedNavigation: (fn: (() => void) | null) => void
  clearSearchTimer: () => void
  cancelRailRequest: () => void
  rememberGalleryAnchor: (explicitIndex?: number, force?: boolean) => void
  route: (push: boolean) => void
  message: (text: string, isError?: boolean) => void
  showTask: (operationId: string) => unknown
  nextFeedIdentity: (readNeighbors: (id: number, cursor?: string) => Promise<CursorNeighbors>) => Promise<{ id: number; round: number } | null>
  continueFeedAfterRemoval: (next: { id: number; round: number }) => Promise<void>
  ensureReadingVisit: (signal: AbortSignal) => Promise<ReadingVisit>
  resetReadingVisit: (visit: ReadingVisit | null) => void
}

export function createReaderController(ctx: ReaderControllerContext) {
  const infoRequest = new LatestIntent()
  let openingKey: string | null = null
  let adjacentPreload: AbortController | null = null
  let openingConsumedSession: string | null = null

  const ordinaryReading = new OrdinaryReadingCache({
    neighbors: (path, signal, readScope) => api<CursorNeighbors>(path, { signal, readScope }),
    opening: (id, revision, signal, readScope) =>
      api<WorkDetail>(ctx.workPath(id, revision, 0, ORDINARY_OPENING_PAGES), { signal, readScope }),
  })

  function abortPreload() {
    adjacentPreload?.abort()
  }

  function clearOpeningKey() {
    openingKey = null
  }

  function cancelInfoRequest() {
    infoRequest.cancel()
  }

  function invalidateOrdinaryReading() {
    adjacentPreload?.abort()
    ordinaryReading.clear()
  }

  function preloadAdjacent(neighbors: CursorNeighbors) {
    adjacentPreload?.abort()
    const controller = (adjacentPreload = new AbortController())
    const query = ctx.scope.value
    const visit = ctx.readingOrder.value === 'random' ? ctx.readingVisit.value : null
    // Only the two immediate neighbors; never recurse through their neighbors.
    for (const direction of ['previous', 'next'] as const) {
      const neighbor = neighbors[direction]
      if (!neighbor) continue
      const target = {
        id: neighbor.work_id,
        cursor: neighbor.cursor,
        revision_id: neighbor.revision_id,
        round: neighbor.round,
      }
      void Promise.all([
        visit
          ? ordinaryReading.readRandomNeighbors(visit.session_id, target.id, target.round ?? ctx.ordinaryRound.value, controller.signal)
          : ordinaryReading.readNeighbors(query, target, neighbors.generation, controller.signal, {
              cursor: neighbors.anchor_cursor,
              direction,
            }),
        ordinaryReading.readOpening(query, target.id, target.revision_id, controller.signal).then(detail =>
          preparePageImage(detail.pages[0], controller.signal),
        ),
      ]).catch(() => {})
    }
  }

  async function readRandomNeighborsWithRecovery(workId: number, round: number, signal: AbortSignal): Promise<CursorNeighbors> {
    let currentRound = round
    for (let attempt = 0; ; attempt++) {
      const visit = await ctx.ensureReadingVisit(signal)
      try {
        return await ordinaryReading.readRandomNeighbors(visit.session_id, workId, currentRound, signal)
      } catch (failure) {
        signal.throwIfAborted()
        if (attempt || !expiredReadingVisit(failure)) throw failure
        ctx.resetReadingVisit(visit)
        invalidateOrdinaryReading()
        currentRound = 0
      }
    }
  }

  async function openWork(index: number, push = true, selectedRevision?: string | null, identity?: OrdinaryTarget) {
    ctx.bookmarks.cancelRefresh()
    if (!ctx.total.value && !identity) return
    if (identity) index = Math.max(0, index)
    const key = `${identity?.id || 'index:' + index}:${selectedRevision || identity?.revision_id || ''}`
    if (ctx.pending.value && openingKey === key) return
    openingKey = key
    ctx.navigationPhase.value = '正在定位作品…'
    ctx.desiredIndex.value = index
    ctx.clearSearchTimer()
    ctx.cancelRailRequest()
    const ticket = ctx.beginNavigation()
    ctx.pending.value = true
    ctx.error.value = ''
    ctx.setFailedNavigation(() => {
      void openWork(index, push, selectedRevision, identity)
    })
    const query = ctx.scope.value
    try {
      let target = identity
      const galleryEntry = Boolean(identity)
      const difference = index - ctx.ordinaryIndex.value
      const direction = difference > 0 ? 'next' : 'previous'
      if (!target) {
        if (!ctx.currentWork.value) throw new Error('请先选择一件作品')
        if (!difference) {
          target = {
            id: ctx.currentWork.value.id,
            cursor: ctx.ordinaryCursor.value || undefined,
            revision_id: ctx.currentWork.value.revision_id,
            round: ctx.ordinaryRound.value,
          }
        } else if (Math.abs(difference) === 1 || ctx.readingOrder.value === 'random') {
          const neighbor = ctx.ordinaryNeighbors.value?.[direction]
          if (!neighbor) throw new Error(direction === 'next' ? '已到当前范围末尾' : '已到当前范围开头')
          target = {
            id: neighbor.work_id,
            cursor: neighbor.cursor,
            revision_id: neighbor.revision_id,
            round: neighbor.round,
          }
        } else {
          const data = await api<CursorGalleryBatch>(
            url('/api/library/cursor', ctx.scope.value, {
              limit: Math.min(500, Math.abs(difference) + 1),
              compact: 1,
              anchor_work_id: ctx.currentWork.value.id,
              ...(ctx.ordinaryCursor.value ? { cursor: ctx.ordinaryCursor.value } : {}),
              direction,
            }),
            { signal: ticket.signal },
          )
          const cards = data.items
          const selected = difference > 0 ? cards.at(-1) : cards[0]
          if (!selected) throw new Error('当前范围没有下一件作品')
          index = Math.max(0, ctx.ordinaryIndex.value + (difference > 0 ? cards.length - 1 : 1 - cards.length))
          target = {
            id: selected.id,
            cursor: selected.cursor || data.boundaries?.[difference > 0 ? cards.length - 1 : 0],
            revision_id: selected.revision_id,
          }
        }
      }
      const initialTargetId = target.id
      const initialRevision = selectedRevision || target.revision_id
      const prefetchedOpening = ordinaryReading.readOpening(query, initialTargetId, initialRevision, ticket.signal)
      prefetchedOpening.catch(() => undefined)
      let neighbors: CursorNeighbors
      if (ctx.readingOrder.value === 'random') {
        neighbors = await readRandomNeighborsWithRecovery(target.id, target.round ?? ctx.ordinaryRound.value, ticket.signal)
      } else {
        try {
          neighbors = await ordinaryReading.readNeighbors(
            query,
            target,
            target.cursor ? ctx.ordinaryNeighbors.value?.generation : undefined,
            ticket.signal,
            !identity && Math.abs(difference) === 1 && ctx.ordinaryCursor.value
              ? { cursor: ctx.ordinaryCursor.value, direction }
              : undefined,
          )
          if (
            target.cursor &&
            ctx.ordinaryNeighbors.value &&
            neighbors.generation !== ctx.ordinaryNeighbors.value.generation &&
            !neighbors.continuation_rebased
          ) {
            throw new ApiReadError('图库定位需要更新', 'cursor_expired')
          }
        } catch (failure) {
          if (!(failure instanceof ApiReadError) || failure.code !== 'cursor_expired') throw failure
          ticket.signal.throwIfAborted()
          ctx.navigationPhase.value = '正在恢复当前位置并继续…'
          // Revalidate once by identity in the original frozen scope, then resume
          // the user's original direction. Invalid/hidden anchors remain explicit.
          const anchorId = !identity && difference ? ctx.currentWork.value!.id : target.id
          invalidateOrdinaryReading()
          ctx.ordinaryRankKnown.value = false
          let rebased: CursorNeighbors | null = null
          let fallbackNeighbors: CursorNeighbors | null = null
          try {
            rebased = await ordinaryReading.readNeighbors(query, { id: anchorId }, undefined, ticket.signal)
          } catch (anchorFailure) {
            if (anchorId === target.id) throw anchorFailure
            ticket.signal.throwIfAborted()
            fallbackNeighbors = await ordinaryReading.readNeighbors(query, { id: target.id }, undefined, ticket.signal)
          }
          if (rebased) {
            if (!identity && difference) {
              const neighbor = rebased[direction]
              if (!neighbor) throw new Error(direction === 'next' ? '已到当前范围末尾' : '已到当前范围开头')
              target = { id: neighbor.work_id, cursor: neighbor.cursor, revision_id: neighbor.revision_id }
              neighbors = await ordinaryReading.readNeighbors(query, target, rebased.generation, ticket.signal)
            } else {
              neighbors = rebased
            }
          } else {
            neighbors = fallbackNeighbors!
          }
        }
      }
      ctx.navigationPhase.value = '正在读取作品信息…'
      const resolvedRevision = selectedRevision || target.revision_id
      const opening =
        target.id === initialTargetId && resolvedRevision === initialRevision
          ? await prefetchedOpening
          : await ordinaryReading.readOpening(query, target.id, resolvedRevision, ticket.signal)
      const detail = { ...opening, bookmark: ctx.bookmarks.state(target.id) || opening.bookmark }
      ctx.navigationPhase.value = '正在准备图片，当前画面会保留…'
      const displayReady = preparePageDisplay(detail.pages[0], ticket.signal)
      adjacentPreload?.abort()
      await displayReady
      if (!ticket.current()) return
      const previousMode = ctx.mode.value
      const previousRound = ctx.ordinaryRound.value
      const isRandom = ctx.readingOrder.value === 'random'
      const resolvedIndex = isRandom ? (neighbors.work_index ?? index) : index
      const nextRound = isRandom ? (neighbors.round ?? 0) : 0
      if (isRandom && previousMode === 'reader' && nextRound > previousRound) {
        ctx.message('新一轮随机阅览')
      }
      ctx.currentWork.value = ctx.infoWork.value = detail
      ctx.ordinaryIndex.value = ctx.desiredIndex.value = resolvedIndex
      ctx.ordinaryRound.value = nextRound
      if (isRandom) {
        ctx.ordinaryRankKnown.value = true
        if (neighbors.total !== undefined) {
          ctx.total.value = neighbors.total
          ctx.totalExact.value = true
        }
      } else if (neighbors.continuation_rebased) {
        ctx.ordinaryRankKnown.value = false
      }
      ctx.ordinaryNeighbors.value = neighbors
      ctx.ordinaryCursor.value = isRandom ? null : neighbors.anchor_cursor
      ctx.cursorExpired.value = false
      ctx.readingEnded.value = false
      ctx.bookmarks.ingest(detail.id, detail.bookmark)
      ctx.bookmarks.refresh(detail.id)
      ctx.initialAnchor.value = { work_id: detail.id, work_index: resolvedIndex, page: 0, index: 0, offset: 0 }
      ctx.activePage.value = null
      ctx.currentAnchor.value = ctx.initialAnchor.value
      if (previousMode === 'feed') ctx.detailOrigin.value = 'feed'
      if (ctx.detailOrigin.value === 'gallery' && (!isRandom || galleryEntry)) {
        ctx.rememberGalleryAnchor(index, true)
        ctx.galleryAnchor.value = index
      } else if (!isRandom) {
        ctx.galleryAnchor.value = index
      }
      ctx.readerReset.value++
      ctx.mode.value = 'reader'
      ctx.section.value = 'library'
      ctx.filterOpen.value = false
      ctx.observeCatalogueData(detail.catalogue_revision)
      preloadAdjacent(neighbors)
      ctx.route(push && previousMode !== 'reader')
    } catch (failure) {
      if (ticket.current()) {
        ctx.cursorExpired.value = failure instanceof ApiReadError && failure.code === 'cursor_expired'
        ctx.error.value = failure instanceof Error ? failure.message : '下一件作品未能载入'
        ctx.desiredIndex.value = ctx.ordinaryIndex.value
      }
    } finally {
      if (ticket.current()) {
        ctx.pending.value = false
        openingKey = null
      }
    }
  }

  function createOrdinaryLoader(): PageLoader {
    const work = ctx.currentWork.value!
    const workIndex = ctx.ordinaryIndex.value
    const session = ctx.sessionKey.value
    const openingWindow = ordinaryOpeningWindow(work)
    return async (offset, limit, signal): Promise<PageBatch> => {
      signal.throwIfAborted()
      if (session !== ctx.sessionKey.value) throw new DOMException('作品读取已被替换', 'AbortError')
      // Show the prepared first pages immediately; subsequent extensions and
      // missing-media refreshes must still read the latest state from the server.
      const prepared = openingConsumedSession !== session ? openingWindow(offset, limit, signal) : null
      openingConsumedSession = session
      const detail =
        prepared || (await api<WorkDetail>(ctx.workPath(work.id, work.revision_id, offset, limit), { signal }))
      return {
        offset,
        total: detail.display_page_count,
        catalogue_revision: detail.catalogue_revision,
        items: detail.pages.map(page => ({
          ...page,
          work_id: work.id,
          work_index: workIndex,
          page: page.index,
          page_count: detail.display_page_count,
          title: detail.title,
          artist_name: detail.artist_name,
          revision_id: detail.revision_id,
          artist_id: detail.artist_id,
          pixiv_id: detail.pixiv_id,
          type: detail.type,
          x_restrict: detail.x_restrict,
          recovery: detail.recovery,
          availability: detail.availability,
          archive: detail.archive,
          processing: detail.processing,
          source_update: detail.source_update,
          next_work_index: detail.display_page_count,
        })),
      }
    }
  }

  async function loadInfo(id: number, refreshRemote = true) {
    const ticket = infoRequest.begin()
    const revision = ctx.mode.value === 'reader' ? ctx.currentWork.value?.revision_id : ctx.activePage.value?.revision_id
    try {
      const work = await ctx.workDetail(id, revision, ticket.signal)
      if (ticket.current()) {
        ctx.infoWork.value = work
        ctx.bookmarks.ingest(id, work.bookmark)
        if (refreshRemote) ctx.bookmarks.refresh(id)
      }
    } catch (failure) {
      if (ticket.current()) ctx.message(failure instanceof Error ? failure.message : '信息未能载入', true)
    }
  }

  async function task(kind: string, workId?: number) {
    try {
      const result = await ctx.writeJson<{ operation_id: string; created: boolean }>('/api/tasks', {
        kind,
        ...(workId ? { work_ids: [workId] } : {}),
      })
      const label =
        ({
          reconcile: '检查并补齐图库',
          check: '检查新作品',
          repair: '补下载',
          verify: '全量核验本地文件',
          backfill: '补回动图原包',
          metadata: '刷新作品信息',
          bookmarks: '同步收藏状态',
        } as Record<string, string>)[kind] || '任务'
      ctx.message(result.created ? `${label}已提交` : `已有相同的${label}任务`)
      await ctx.showTask(result.operation_id)
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '任务未能提交', true)
    }
  }

  async function readCursorNeighborsWithRebase(id: number, cursor?: string) {
    try {
      return await api<CursorNeighbors>(
        url(`/api/works/${id}/cursor-neighbors`, ctx.scope.value, cursor ? { cursor } : {}),
      )
    } catch (failure) {
      if (failure instanceof ApiReadError && failure.code === 'cursor_expired' && cursor) {
        return await api<CursorNeighbors>(url(`/api/works/${id}/cursor-neighbors`, ctx.scope.value))
      }
      throw failure
    }
  }

  async function changeOrdinaryOrder(value: string) {
    const order: ReadingOrder = value === 'random' ? 'random' : 'sequential'
    if (order === ctx.readingOrder.value) return
    const work = ctx.currentWork.value
    if (!work || ctx.mode.value !== 'reader') {
      ctx.readingOrder.value = order
      try {
        localStorage.setItem('pixiv-local-reading-order', order)
      } catch {
        /* optional preference */
      }
      return
    }
    const ticket = ctx.beginNavigation()
    ctx.pending.value = true
    ctx.error.value = ''
    ctx.navigationPhase.value = '正在准备阅览顺序，当前画面会保留…'
    ctx.setFailedNavigation(() => {
      void changeOrdinaryOrder(value)
    })
    try {
      invalidateOrdinaryReading()
      const neighbors =
        order === 'random'
          ? await readRandomNeighborsWithRecovery(work.id, 0, ticket.signal)
          : await ordinaryReading.readNeighbors(
              ctx.scope.value,
              { id: work.id, revision_id: work.revision_id },
              undefined,
              ticket.signal,
            )
      if (!ticket.current() || ctx.mode.value !== 'reader' || ctx.currentWork.value?.id !== work.id) return
      ctx.readingOrder.value = order
      try {
        localStorage.setItem('pixiv-local-reading-order', order)
      } catch {
        /* optional preference */
      }
      ctx.ordinaryNeighbors.value = neighbors
      if (order === 'random') {
        ctx.ordinaryRankKnown.value = true
        ctx.ordinaryIndex.value = ctx.desiredIndex.value = neighbors.work_index ?? 0
        ctx.ordinaryRound.value = neighbors.round ?? 0
        ctx.ordinaryCursor.value = null
        if (neighbors.total !== undefined) {
          ctx.total.value = neighbors.total
          ctx.totalExact.value = true
        }
      } else {
        ctx.ordinaryRankKnown.value = false
        ctx.ordinaryRound.value = 0
        ctx.ordinaryCursor.value = neighbors.anchor_cursor
      }
      ctx.cursorExpired.value = false
      preloadAdjacent(neighbors)
    } catch (failure) {
      if (ticket.current()) ctx.message(failure instanceof Error ? failure.message : '切换顺序失败', true)
    } finally {
      if (ticket.current()) ctx.pending.value = false
    }
  }

  async function nextIdentity() {
    if (ctx.mode.value === 'reader' && ctx.currentWork.value) {
      if (ctx.readingOrder.value === 'random' && ctx.readingVisit.value) {
        const nearby = await ordinaryReading.readRandomNeighbors(
          ctx.readingVisit.value.session_id,
          ctx.currentWork.value.id,
          ctx.ordinaryRound.value,
          new AbortController().signal,
        )
        const chosen = nearby.next || nearby.previous
        return chosen ? { id: chosen.work_id, round: chosen.round ?? ctx.ordinaryRound.value } : null
      }
      const nearby = await readCursorNeighborsWithRebase(ctx.currentWork.value.id, ctx.ordinaryCursor.value || undefined)
      const chosen = nearby.next || nearby.previous
      return chosen ? { id: chosen.work_id, round: 0 } : null
    }
    if (ctx.mode.value === 'feed' && ctx.activePage.value) {
      return await ctx.nextFeedIdentity(readCursorNeighborsWithRebase)
    }
    return null
  }

  async function continueAfterRemoval(id: number, next: { id: number; round: number } | null) {
    ctx.invalidateWorkCache(id)
    invalidateOrdinaryReading()
    ctx.infoOpen.value = false
    ctx.total.value = Math.max(0, ctx.total.value - 1)
    if (ctx.hasReadingVisit()) await ctx.excludeFromReadingVisit(id)
    if (!next) {
      ctx.readingEnded.value = true
      return
    }
    if (ctx.mode.value === 'reader') {
      ctx.ordinaryCursor.value = null
      await openWork(ctx.ordinaryIndex.value, false, undefined, { id: next.id, round: next.round })
      return
    }
    await ctx.continueFeedAfterRemoval(next)
  }

  async function hidden() {
    if (!ctx.infoWork.value) return
    const work = ctx.infoWork.value
    const hiding = !work.is_hidden
    const showHidden = new URLSearchParams(ctx.scope.value).get('show_hidden') === '1'
    let next: { id: number; round: number } | null = null
    try {
      if (hiding && !showHidden) {
        try {
          next = await nextIdentity()
        } catch {
          /* Fall back cleanly if cursor lookup fails */
        }
      }
      await ctx.writeJson(`/api/works/${work.id}/preferences`, { hidden: hiding }, 'PATCH')
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '操作失败', true)
      return
    }
    work.is_hidden = hiding
    if (ctx.currentWork.value?.id === work.id) ctx.currentWork.value.is_hidden = hiding
    if (hiding && !showHidden) {
      try {
        await continueAfterRemoval(work.id, next)
      } catch (failure) {
        ctx.message(failure instanceof Error ? failure.message : '已隐藏，但下一件作品未能载入', true)
      }
    } else {
      ctx.invalidateWorkCache(work.id)
      invalidateOrdinaryReading()
    }
    ctx.message(hiding ? '已隐藏作品' : '已取消隐藏')
  }

  async function bookmarkSync() {
    if (ctx.infoWork.value) {
      try {
        await ctx.bookmarks.sync(ctx.infoWork.value.id)
      } catch (failure) {
        ctx.message(failure instanceof Error ? failure.message : '收藏状态未能核对', true)
      }
    }
  }

  async function remove() {
    if (!ctx.infoWork.value) return
    ctx.removePrompt.value = false
    const id = ctx.infoWork.value.id
    let next: { id: number; round: number } | null = null
    let result: { operation_id: string }
    try {
      try {
        next = await nextIdentity()
      } catch {
        /* Fall back cleanly if cursor lookup fails */
      }
      result = await ctx.writeJson<{ operation_id: string }>('/api/works/delete', { work_ids: [id], confirmed: true })
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '删除未成功', true)
      return
    }
    try {
      await continueAfterRemoval(id, next)
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '已加入删除任务，但下一件作品未能载入', true)
    }
    await ctx.showTask(result.operation_id)
  }

  async function bookmarkPage(page: PageData) {
    if (page.bookmark) ctx.bookmarks.ingest(page.work_id, page.bookmark)
    try {
      await ctx.bookmarks.add(page.work_id)
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '收藏未完成', true)
    }
  }

  function managePage(page: PageData) {
    ctx.activePage.value = page
    ctx.infoOpen.value = true
    void loadInfo(page.work_id)
  }

  async function openFolder(id: number) {
    try {
      await api(`/illust/${id}/open-folder`, { method: 'POST' })
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '本地文件夹未能打开', true)
    }
  }

  async function rateWork(id: number, value: number) {
    if (ctx.ratingSaves.value.has(id)) return
    ctx.ratingSaves.value.add(id)
    try {
      await ctx.writeJson(`/api/works/${id}/preferences`, { rating: value })
      ctx.recentRatings.value.delete(id)
      ctx.recentRatings.value.set(id, value)
      if (ctx.recentRatings.value.size > 120) ctx.recentRatings.value.delete(ctx.recentRatings.value.keys().next().value!)
      if (ctx.infoWork.value?.id === id) ctx.infoWork.value.rating = value
      if (ctx.currentWork.value?.id === id) ctx.currentWork.value.rating = value
      if (ctx.activePage.value?.work_id === id) ctx.activePage.value.rating = value
      ctx.invalidateWorkCache(id)
      invalidateOrdinaryReading()
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '评分未能保存', true)
    } finally {
      ctx.ratingSaves.value.delete(id)
    }
  }

  function refreshCurrentWork() {
    const target = ctx.mode.value === 'reader' ? ctx.currentWork.value : null
    if (!target) return
    const ticket = ctx.beginStatusRequest()
    void ctx
      .workDetail(target.id, target.revision_id, ticket.signal, true)
      .then(work => {
        if (
          ticket.current() &&
          ctx.mode.value === 'reader' &&
          ctx.currentWork.value === target &&
          !isOlderCatalogue(work.catalogue_revision, target.catalogue_revision)
        ) {
          ctx.currentWork.value = work
          if (ctx.infoOpen.value && ctx.infoWork.value?.id === work.id) ctx.infoWork.value = work
          ctx.observeCatalogueData(work.catalogue_revision)
        }
      })
      .catch(() => {
        /* The current image and navigation stay usable. */
      })
  }

  return {
    abortPreload,
    bookmarkPage,
    bookmarkSync,
    cancelInfoRequest,
    changeOrdinaryOrder,
    clearOpeningKey,
    createOrdinaryLoader,
    hidden,
    invalidateOrdinaryReading,
    loadInfo,
    managePage,
    openFolder,
    openWork,
    ordinaryReading,
    preloadAdjacent,
    rateWork,
    refreshCurrentWork,
    remove,
    task,
  }
}
