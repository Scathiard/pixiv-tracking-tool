import { api, ApiReadError, preparePageDisplay, url } from '../api.ts'
import { CursorReading, type CursorPageBatch } from '../state/cursorReading.ts'
import type { CursorNeighbors } from '../state/ordinaryReading.ts'
import {
  expiredReadingVisit,
  locateVisit,
  needsIdentityPrevious,
  RandomReadingPreparation,
  releaseVisit,
  saveReadingOrder,
  visitPages,
  type ReadingOrder,
  type ReadingVisit,
} from '../state/reading.ts'
import type { StreamCandidate, StreamInitialOpening, StreamNeighborLoader } from '../state/streamReader.ts'
import type { Section, Anchor, Mode, PageBatch, PageData, PageLoader, WorkDetail } from '../types.ts'
import type { Ref } from './galleryController.ts'

export interface StreamSource {
  loader: PageLoader
  prepareNeighbor: StreamNeighborLoader
  commit: () => void
}

export interface FeedControllerContext {
  mode: Ref<Mode>
  scope: Ref<string>
  section: Ref<Section>
  pending: Ref<boolean>
  error: Ref<string>
  total: Ref<number>
  cursorExpired: Ref<boolean>
  filterOpen: Ref<boolean>
  infoOpen: Ref<boolean>
  infoWork: Ref<WorkDetail | null>
  currentWork: Ref<WorkDetail | null>
  activePage: Ref<PageData | null>
  initialAnchor: Ref<Anchor | null>
  currentAnchor: Ref<Anchor | null>
  readingVisit: Ref<ReadingVisit | null>
  streamReadingOrder: Ref<ReadingOrder>
  ordinaryReadingOrder: Ref<ReadingOrder>
  flowOrdinalKnown: Ref<boolean>
  readingEnded: Ref<boolean>
  readerReset: Ref<number>
  navigationPhase: Ref<string>
  readerActivity: Ref<{ phase: string; error: string }>
  streamInitialOpening: Ref<StreamInitialOpening | null>
  sessionKey: { readonly value: string }
  beginNavigation: () => { signal: AbortSignal; current: () => boolean }
  setFailedNavigation: (fn: (() => void) | null) => void
  rememberGalleryAnchor: (explicitIndex?: number, force?: boolean) => void
  clearSearchTimer: () => void
  cancelRailRequest: () => void
  route: (push: boolean) => void
  message: (text: string, isError?: boolean) => void
  ingestBookmark: (id: number, bookmark: PageData['bookmark']) => void
  refreshBookmark: (id: number) => void
  loadInfo: (id: number, refreshRemote?: boolean) => Promise<void>
}

export function createFeedController(ctx: FeedControllerContext) {
  let cursorFeed: CursorReading | null = null
  const randomPreparation = new RandomReadingPreparation()
  let randomWarmTimer = 0
  let randomWarm: AbortController | null = null
  let randomLocation: { session: string; work: number; anchor: Anchor } | null = null
  const activeReadingOrder = () => (ctx.mode.value === 'feed' ? ctx.streamReadingOrder.value : ctx.ordinaryReadingOrder.value)

  function setCursorFeed(feed: CursorReading | null) {
    cursorFeed = feed
  }

  function getCursorFeed() {
    return cursorFeed
  }

  function clearRandomLocation() {
    randomLocation = null
  }

  function resetVisit(visit: ReadingVisit | null = ctx.readingVisit.value) {
    if (visit && ctx.readingVisit.value === visit) {
      releaseVisit(visit)
      ctx.readingVisit.value = null
    }
    randomPreparation.clear()
    randomLocation = null
  }

  async function ensureVisit(signal: AbortSignal) {
    if (ctx.readingVisit.value) return ctx.readingVisit.value
    ctx.navigationPhase.value = '正在准备随机清单，当前画面会保留…'
    const visit = await randomPreparation.take(ctx.scope.value, signal)
    if (signal.aborted) {
      releaseVisit(visit)
      signal.throwIfAborted()
    }
    ctx.readingVisit.value = visit
    return visit
  }

  function stopRandomWarm() {
    clearTimeout(randomWarmTimer)
    randomWarmTimer = 0
    randomWarm?.abort()
    randomWarm = null
  }

  function queueRandomWarm() {
    stopRandomWarm()
    if (
      ctx.section.value !== 'library' ||
      ctx.mode.value === 'gallery' ||
      activeReadingOrder() !== 'sequential' ||
      ctx.pending.value ||
      ctx.readerActivity.value.phase ||
      document.visibilityState !== 'visible'
    ) {
      return
    }
    const query = ctx.scope.value
    const id = ctx.activePage.value?.work_id || ctx.currentWork.value?.id
    randomWarmTimer = window.setTimeout(() => {
      randomWarmTimer = 0
      const controller = (randomWarm = new AbortController())
      void (async () => {
        const visit = ctx.readingVisit.value || (await randomPreparation.warm(query))
        if (controller.signal.aborted || query !== ctx.scope.value) return
        if (id && (randomLocation?.session !== visit.session_id || randomLocation.work !== id)) {
          const anchor = await locateVisit(visit, id, 'random', 0, controller.signal)
          if (!controller.signal.aborted && query === ctx.scope.value) {
            randomLocation = { session: visit.session_id, work: id, anchor }
          }
        }
      })()
        .catch(failure => {
          if (!controller.signal.aborted && expiredReadingVisit(failure)) {
            randomPreparation.clear()
            randomLocation = null
            if (activeReadingOrder() === 'sequential' && ctx.readingVisit.value) {
              releaseVisit(ctx.readingVisit.value)
              ctx.readingVisit.value = null
            }
          }
        })
        .finally(() => {
          if (randomWarm === controller) randomWarm = null
        })
    }, 350)
  }

  async function randomTarget(page: PageData | null, signal: AbortSignal) {
    for (let attempt = 0; ; attempt++) {
      const visit = await ensureVisit(signal)
      try {
        ctx.navigationPhase.value = page ? '正在定位当前作品在随机清单中的位置…' : '正在读取随机首件…'
        const found = page
          ? randomLocation?.session === visit.session_id && randomLocation.work === page.work_id
            ? randomLocation.anchor
            : await locateVisit(visit, page.work_id, 'random', 0, signal)
          : null
        const index = found ? found.index + (page?.page || 0) : 0
        ctx.navigationPhase.value = '正在读取当前作品页…'
        const batch = await visitPages(visit, 'random', index, 4, signal)
        const first = batch.items[0]
        if (!first || (page && (first.work_id !== page.work_id || first.page !== page.page))) {
          throw new Error('当前作品页已不在此阅读范围内，请返回后重试')
        }
        ctx.navigationPhase.value = '正在准备当前页原图，当前画面会保留…'
        await preparePageDisplay(first, signal)
        return { batch, first }
      } catch (failure) {
        signal.throwIfAborted()
        if (attempt || !expiredReadingVisit(failure)) throw failure
        if (ctx.readingVisit.value === visit) {
          releaseVisit(visit)
          ctx.readingVisit.value = null
        }
        randomPreparation.clear()
        randomLocation = null
      }
    }
  }

  function createStreamSource(
    feed: CursorReading | null = cursorFeed,
    visit: ReadingVisit | null = ctx.readingVisit.value,
    order: ReadingOrder = ctx.streamReadingOrder.value,
    query: string = ctx.scope.value,
    ordinalKnown = ctx.flowOrdinalKnown.value,
  ): StreamSource {
    const loader: PageLoader =
      order === 'random'
        ? (offset, limit, signal) => visitPages(visit!, order, offset, limit, signal)
        : (offset, limit, signal) => feed!.load(offset, limit, signal)
    const commit = () => {
      if (ctx.scope.value !== query || ctx.mode.value !== 'feed') return
      cursorFeed = feed
      ctx.flowOrdinalKnown.value = order === 'random' || ordinalKnown
    }
    const prepareNeighbor: StreamNeighborLoader = async (page, direction, signal) => {
      if (order === 'sequential' && direction < 0 && needsIdentityPrevious(page)) {
        let nearby: CursorNeighbors
        try {
          nearby = await api<CursorNeighbors>(
            url('/api/works/' + page.work_id + '/cursor-neighbors', query, page.work_cursor ? { cursor: page.work_cursor } : {}),
            { signal, priority: 'high' },
          )
        } catch (failure) {
          if (!(failure instanceof ApiReadError) || failure.code !== 'cursor_expired' || !page.work_cursor) throw failure
          signal.throwIfAborted()
          nearby = await api<CursorNeighbors>(url('/api/works/' + page.work_id + '/cursor-neighbors', query), { signal, priority: 'high' })
        }
        if (!nearby.previous) return null
        const previous = nearby.previous
        const start = Math.max(0, previous.page_count - 4)
        const batch = await api<CursorPageBatch>(
          url('/api/library/cursor/feed', query, {
            cursor: previous.cursor,
            anchor_work_id: previous.work_id,
            page: start,
            index: start,
            work_index: 0,
            limit: Math.min(4, previous.page_count),
          }),
          { signal, priority: 'high' },
        )
        signal.throwIfAborted()
        const target = batch.items.find(item => item.work_id === previous.work_id && item.page === previous.page_count - 1)
        if (!target) throw new Error('上一件作品已移出这个范围')
        const fork = new CursorReading(query)
        fork.seed(batch)
        const source = createStreamSource(fork, visit, order, query, false)
        return { batch, target, ...source, tail: true }
      }
      const index = direction > 0 ? (page.has_next_work === false ? null : page.next_work_index) : page.previous_work_index
      if (index == null || index < 0) return null
      const fork = order === 'sequential' ? feed!.fork() : null
      const source = createStreamSource(fork, visit, order, query, ordinalKnown)
      if (direction < 0 && page.index - page.page > index) {
        const last = page.index - page.page - 1
        const start = Math.max(index, last - 3)
        const batch = await source.loader(start, last - start + 1, signal)
        signal.throwIfAborted()
        const target = batch.items.find(item => item.index === last)
        if (!target) throw new Error('上一件作品的末页暂时无法读取')
        return { batch, target, ...source, tail: true }
      }
      let batch = await source.loader(index, 4, signal)
      signal.throwIfAborted()
      let target = batch.items.find(item => item.index === index)
      if (!target) return null
      if (direction < 0) {
        const last = target.index - target.page + target.page_count - 1
        const start = Math.max(target.index - target.page, last - 3)
        batch = await source.loader(start, last - start + 1, signal)
        signal.throwIfAborted()
        target = batch.items.find(item => item.index === last)
        if (!target) throw new Error('上一件作品的末页暂时无法读取')
      }
      const candidate: StreamCandidate = { batch, target, ...source, tail: direction < 0 }
      return candidate
    }
    return { loader, prepareNeighbor, commit }
  }

  function createFeedLoader(): PageLoader {
    const visit = ctx.readingVisit.value
    const order = ctx.streamReadingOrder.value
    const feed = cursorFeed!
    return order === 'sequential'
      ? (offset, limit, signal) => feed.load(offset, limit, signal)
      : (offset, limit, signal) => visitPages(visit!, order, offset, limit, signal)
  }

  async function enterFeed(push = true, fromCurrent = true) {
    if (!ctx.total.value) return
    ctx.rememberGalleryAnchor()
    ctx.clearSearchTimer()
    ctx.cancelRailRequest()
    ctx.navigationPhase.value = '正在打开流式阅览…'
    const ticket = ctx.beginNavigation()
    ctx.pending.value = true
    ctx.error.value = ''
    ctx.setFailedNavigation(() => {
      void enterFeed(push)
    })
    try {
      let prepared: CursorReading | null = null
      const detail = ctx.currentWork.value
      const detailPage = detail?.pages.find(page => page.index === (ctx.currentAnchor.value?.page || 0)) || detail?.pages[0]
      const selected: PageData | null =
        fromCurrent && ctx.mode.value === 'reader'
          ? ctx.activePage.value ||
            (detail && detailPage
              ? {
                  ...detailPage,
                  work_id: detail.id,
                  work_index: 0,
                  page: detailPage.index,
                  page_count: detail.display_page_count,
                  next_work_index: detail.display_page_count,
                  title: detail.title,
                  artist_name: detail.artist_name,
                  artist_id: detail.artist_id,
                  pixiv_id: detail.pixiv_id,
                  type: detail.type,
                  x_restrict: detail.x_restrict,
                  revision_id: detail.revision_id,
                }
              : null)
          : null
      let first: PageData | undefined
      let selectedBatch: PageBatch | null = null
      if (ctx.streamReadingOrder.value === 'random') {
        const result = await randomTarget(selected, ticket.signal)
        first = result.first
        selectedBatch = result.batch
      } else {
        prepared = new CursorReading(ctx.scope.value)
        if (selected) prepared.recover({ ...selected, index: selected.page, work_index: 0, next_work_index: selected.page_count })
        selectedBatch = await prepared.load(selected?.page || 0, 4, ticket.signal)
        first = selectedBatch.items[0]
        if (selected && (first?.work_id !== selected.work_id || first.page !== selected.page)) {
          throw new Error('当前作品页已不在此阅读范围内，请返回后重试')
        }
        await preparePageDisplay(first, ticket.signal)
      }
      if (!first) throw new Error('当前范围已变化，请刷新图库')
      const found = { work_id: first.work_id, page: first.page, index: first.index, work_index: first.work_index }
      if (!ticket.current()) return
      cursorFeed = prepared
      ctx.flowOrdinalKnown.value = !selected || ctx.streamReadingOrder.value === 'random'
      ctx.cursorExpired.value = false
      ctx.initialAnchor.value = { ...found, offset: 0 }
      ctx.currentAnchor.value = ctx.initialAnchor.value
      ctx.readerReset.value++
      ctx.readingEnded.value = false
      ctx.activePage.value = null
      ctx.infoWork.value = null
      ctx.infoOpen.value = false
      ctx.filterOpen.value = false
      ctx.mode.value = 'feed'
      ctx.section.value = 'library'
      if (selectedBatch) ctx.streamInitialOpening.value = { sessionKey: ctx.sessionKey.value, batch: selectedBatch }
      ctx.route(push)
    } catch (failure) {
      if (ticket.current()) ctx.error.value = failure instanceof Error ? failure.message : '流式阅览未能打开'
    } finally {
      if (ticket.current()) ctx.pending.value = false
    }
  }

  async function recoverFeed(page: PageData | null) {
    if (ctx.streamReadingOrder.value !== 'sequential') return
    ctx.navigationPhase.value = '正在恢复当前位置…'
    const ticket = ctx.beginNavigation()
    ctx.pending.value = true
    try {
      const feed = new CursorReading(ctx.scope.value)
      feed.recover(page || undefined)
      const first = (await feed.load(page?.index || 0, 1, ticket.signal)).items[0]
      if (!ticket.current()) return
      cursorFeed = feed
      ctx.flowOrdinalKnown.value = false
      ctx.initialAnchor.value = first
        ? { work_id: first.work_id, work_index: first.work_index, page: first.page, index: first.index, offset: 0 }
        : null
      ctx.activePage.value = null
      ctx.readerReset.value++
      ctx.error.value = ''
    } catch (failure) {
      if (ticket.current()) ctx.error.value = failure instanceof Error ? failure.message : '当前位置已移出范围，请返回图库'
    } finally {
      if (ticket.current()) ctx.pending.value = false
    }
  }

  async function changeReadingOrder(value: string) {
    const order: ReadingOrder = value === 'random' ? 'random' : 'sequential'
    if (order === ctx.streamReadingOrder.value) return
    const page = ctx.activePage.value
    const offset = ctx.currentAnchor.value?.offset || 0
    const ticket = ctx.beginNavigation()
    ctx.pending.value = true
    ctx.error.value = ''
    ctx.navigationPhase.value = '正在准备阅览顺序，当前画面会保留…'
    ctx.setFailedNavigation(() => {
      void changeReadingOrder(value)
    })
    try {
      let anchor: Anchor | null = null
      let prepared: CursorReading | null = null
      let selectedBatch: PageBatch | null = null
      if (order === 'random') {
        const result = await randomTarget(page, ticket.signal)
        const first = result.first
        selectedBatch = result.batch
        anchor = { work_id: first.work_id, work_index: first.work_index, index: first.index, page: first.page, offset }
      } else {
        prepared = new CursorReading(ctx.scope.value)
        if (page) prepared.recover({ ...page, index: page.page, work_index: 0, next_work_index: page.page_count })
        selectedBatch = await prepared.load(page?.page || 0, 4, ticket.signal)
        const first = selectedBatch.items[0]
        if (!first || (page && (first.work_id !== page.work_id || first.page !== page.page))) {
          throw new Error('当前作品页已不在此阅读范围内，请返回后重试')
        }
        await preparePageDisplay(first, ticket.signal)
        anchor = { work_id: first.work_id, work_index: first.work_index, index: first.index, page: first.page, offset }
      }
      if (!ticket.current()) return
      cursorFeed = prepared
      ctx.flowOrdinalKnown.value = order === 'random'
      ctx.streamReadingOrder.value = order
      saveReadingOrder('stream', order)
      ctx.initialAnchor.value = anchor
      ctx.readerReset.value++
      ctx.readingEnded.value = false
      if (selectedBatch) ctx.streamInitialOpening.value = { sessionKey: ctx.sessionKey.value, batch: selectedBatch }
    } catch (failure) {
      if (ticket.current()) ctx.error.value = failure instanceof Error ? failure.message : '切换顺序失败'
    } finally {
      if (ticket.current()) ctx.pending.value = false
    }
  }

  function focused(page: PageData, anchor: Anchor) {
    if (ctx.streamInitialOpening.value?.sessionKey === ctx.sessionKey.value) ctx.streamInitialOpening.value = null
    if (ctx.mode.value === 'feed' && ctx.streamReadingOrder.value === 'sequential') cursorFeed?.remember([page])
    const changedWork = ctx.activePage.value?.work_id !== page.work_id
    if (ctx.mode.value === 'feed' && (page.round || 0) > (ctx.activePage.value?.round || 0)) {
      ctx.message('新一轮随机阅览')
    }
    if (page.bookmark) ctx.ingestBookmark(page.work_id, page.bookmark)
    ctx.activePage.value = page
    ctx.currentAnchor.value = anchor
    if (changedWork) ctx.refreshBookmark(page.work_id)
    if (ctx.infoOpen.value && ctx.infoWork.value?.id !== page.work_id) void ctx.loadInfo(page.work_id)
  }

  async function nextFeedIdentity(readNeighbors: (id: number, cursor?: string) => Promise<CursorNeighbors>) {
    const page = ctx.activePage.value
    if (!page) return null
    if (ctx.streamReadingOrder.value === 'sequential') {
      const nearby = await readNeighbors(page.work_id, page.work_cursor)
      const chosen = nearby.next || nearby.previous
      return chosen ? { id: chosen.work_id, round: 0 } : null
    }
    const batch = await visitPages(
      ctx.readingVisit.value!,
      ctx.streamReadingOrder.value,
      page.next_work_index,
      1,
      new AbortController().signal,
    )
    const next = batch.items[0]
    return next && next.work_id !== page.work_id ? { id: next.work_id, round: next.round || 0 } : null
  }

  async function continueFeedAfterRemoval(next: { id: number; round: number }) {
    if (ctx.streamReadingOrder.value === 'random') {
      const ticket = ctx.beginNavigation()
      const found = await locateVisit(ctx.readingVisit.value!, next.id, 'random', next.round, ticket.signal)
      if (!ticket.current()) return
      ctx.initialAnchor.value = { ...found, offset: 0 }
      ctx.activePage.value = null
      ctx.readerReset.value++
    } else {
      const feed = new CursorReading(ctx.scope.value)
      const ticket = ctx.beginNavigation()
      feed.recover({
        ...ctx.activePage.value!,
        work_id: next.id,
        page: 0,
        page_count: 1,
        index: 0,
        work_index: 0,
        next_work_index: 1,
        work_cursor: undefined,
      })
      const first = (await feed.load(0, 1, ticket.signal)).items[0]
      if (!ticket.current() || !first) return
      cursorFeed = feed
      ctx.flowOrdinalKnown.value = false
      ctx.initialAnchor.value = {
        work_id: first.work_id,
        work_index: first.work_index,
        page: first.page,
        index: first.index,
        offset: 0,
      }
      ctx.activePage.value = null
      ctx.readerReset.value++
    }
  }

  function resetScopeState() {
    stopRandomWarm()
    randomPreparation.clear()
    clearRandomLocation()
    ctx.streamInitialOpening.value = null
    if (ctx.section.value !== 'library') {
      releaseVisit(ctx.readingVisit.value)
      ctx.readingVisit.value = null
    }
  }

  function dispose() {
    stopRandomWarm()
    randomPreparation.clear()
    releaseVisit(ctx.readingVisit.value)
  }

  return {
    changeReadingOrder,
    clearRandomLocation,
    continueFeedAfterRemoval,
    createFeedLoader,
    createStreamSource,
    dispose,
    ensureVisit,
    enterFeed,
    focused,
    getCursorFeed,
    nextFeedIdentity,
    queueRandomWarm,
    randomPreparation,
    randomTarget,
    recoverFeed,
    resetScopeState,
    resetVisit,
    setCursorFeed,
    stopRandomWarm,
  }
}
