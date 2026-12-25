import type { Router } from 'vue-router'
import { api, preparePageDisplay, url } from '../api.ts'
import { LatestIntent } from '../interaction.ts'
import { activeUgoira } from '../state/activeUgoira.ts'
import { positionKey } from '../positions.ts'
import { CursorReading } from '../state/cursorReading.ts'
import { readLibraryEntry, type GallerySeed } from '../state/libraryEntry.ts'
import { ordinaryRandomNeighborPath, type CursorNeighbors, type OrdinaryReadingCache } from '../state/ordinaryReading.ts'
import { expiredReadingVisit, loadReadingOrders, releaseVisit, startVisit, visitPages, type ReadingOrder, type ReadingVisit } from '../state/reading.ts'
import {
  hasNewWorks,
  normalizeGalleryBatch,
  type Anchor,
  type CursorGalleryBatch,
  type GalleryBatch,
  type Mode,
  type PageBatch,
  type PageData,
  type WorkDetail,
  type Section,
} from '../types.ts'
import { buildEntryQueryWithSavedAnchor, resolveSeedAnchor, type GalleryAnchorStore, type Ref } from './galleryController.ts'

export interface StartupStatusProbe {
  state: 'ready' | 'required' | 'preparing' | 'activating' | 'starting' | 'failed'
  stage: string
  message: string | null
  can_start: boolean
  activated: boolean
  backup?: string | null
  candidate?: string | null
}

export function shouldReturnToCachedGallery(params: {
  browserPath: string
  browserQuery: string
  ready: boolean
  section: Section
  mode: Mode
  cursorExpired: boolean
  currentScope: string
}): boolean {
  return (
    params.browserPath === '/' &&
    params.ready &&
    params.section === 'library' &&
    params.mode !== 'gallery' &&
    !params.cursorExpired &&
    positionKey(params.browserQuery) === positionKey(params.currentScope)
  )
}

export function buildRouteTarget(params: {
  section: Section
  artistId: number | null
  mode: Mode
  scope: string
  detailOrigin: 'gallery' | 'feed' | 'artists'
  originArtistId: number | null
  galleryAnchor: number
  pageSize: number
  currentWorkId?: number
  currentRevisionId?: string | null
}): { path: string; query: Record<string, string | string[]> } {
  const path =
    params.section === 'settings' || params.section === 'issues'
      ? `/${params.section}`
      : params.section === 'artists'
        ? params.artistId
          ? `/artist/${params.artistId}`
          : '/artists'
        : params.mode === 'gallery'
          ? '/'
          : params.mode === 'feed'
            ? '/flow'
            : '/illust/' + params.currentWorkId!
  const urlParams = params.section === 'library' ? new URLSearchParams(params.scope) : new URLSearchParams()
  if (params.section === 'library' && params.mode === 'reader' && params.detailOrigin !== 'gallery') {
    urlParams.set('origin', params.detailOrigin)
    if (params.detailOrigin === 'artists' && params.originArtistId) {
      urlParams.set('origin_artist', String(params.originArtistId))
    }
  }
  if (params.section === 'library' && params.mode === 'gallery') {
    urlParams.set('page', String(Math.floor(params.galleryAnchor / params.pageSize) + 1))
  }
  if (params.section === 'library' && params.mode === 'reader' && params.currentRevisionId) {
    urlParams.set('revision_id', params.currentRevisionId)
  }
  const query: Record<string, string | string[]> = {}
  for (const [name, value] of urlParams) {
    const previous = query[name]
    query[name] = previous === undefined ? value : Array.isArray(previous) ? [...previous, value] : [previous, value]
  }
  return { path, query }
}

export interface LifecycleControllerContext {
  ready: Ref<boolean>
  pending: Ref<boolean>
  error: Ref<string>
  mode: Ref<Mode>
  scope: Ref<string>
  section: Ref<Section>
  artistId: Ref<number | null>
  detailOrigin: Ref<'gallery' | 'feed' | 'artists'>
  originArtistId: Ref<number | null>
  homeScope: Ref<string>
  searchText: Ref<string>
  sortChoice: Ref<string>
  composing: Ref<boolean>
  sidebarCollapsed: Ref<boolean>
  mobileMenuOpen: Ref<boolean>
  filterOpen: Ref<boolean>
  infoOpen: Ref<boolean>
  removePrompt: Ref<boolean>
  streamPanelOpen: Ref<boolean>
  newContent: Ref<boolean>
  checkingNewContent: Ref<boolean>
  total: Ref<number>
  totalExact: Ref<boolean>
  cursorExpired: Ref<boolean>
  railCounts: Ref<{ all: number | null; recent: number | null; favorites: number | null }>
  notification: Ref<string>
  notificationError: Ref<boolean>
  startup: Ref<StartupStatusProbe | null>
  pageSize: Ref<number>
  continuous: Ref<boolean>
  galleryAnchor: Ref<number>
  galleryReset: Ref<number>
  gallerySeed: Ref<GallerySeed | null>
  galleryOrdinalKnown: Ref<boolean>
  ordinaryRankKnown: Ref<boolean>
  ordinaryRound: Ref<number>
  ordinaryIndex: Ref<number>
  desiredIndex: Ref<number>
  ordinaryCursor: Ref<string | null>
  ordinaryNeighbors: Ref<CursorNeighbors | null>
  readerReset: Ref<number>
  readingVisit: Ref<ReadingVisit | null>
  ordinaryReadingOrder: Ref<ReadingOrder>
  streamReadingOrder: Ref<ReadingOrder>
  flowOrdinalKnown: Ref<boolean>
  readingEnded: Ref<boolean>
  navigationPhase: Ref<string>
  readerActivity: Ref<{ phase: string; error: string }>
  currentWork: Ref<WorkDetail | null>
  infoWork: Ref<WorkDetail | null>
  activePage: Ref<PageData | null>
  initialAnchor: Ref<Anchor | null>
  currentAnchor: Ref<Anchor | null>
  zoomPage: Ref<PageData | null>
  streamInitialOpening: Ref<{ sessionKey: string; batch: PageBatch } | null>
  sessionKey: { readonly value: string }
  router: Pick<Router, 'resolve' | 'push' | 'replace'>
  getBrowserRoute: () => { fullPath: string; path: string }
  getReaderHandle: () => {
    cancel?: () => void
    retry?: () => void
    stepPage?: (delta: number) => void
    scrollBy?: (pixels: number) => void
    navigateWork?: (delta: number) => void
  } | null
  getGalleryViewHandle: () => { isAtBeginning?: () => boolean } | null
  anchors: GalleryAnchorStore
  ordinaryReading: OrdinaryReadingCache
  invalidateOrdinaryReading: () => void
  abortPreload: () => void
  clearOpeningKey: () => void
  cancelInfoRequest: () => void
  clearSearchTimer: () => void
  cancelRailRequest: () => void
  setCursorFeed: (feed: CursorReading | null) => void
  setHomeScope: (query: string) => void
  loadScopes: () => Promise<void>
  closeMobileMenu: () => void
  openWork: (index: number) => Promise<void>
  gallery: (push?: boolean) => void
  loadInfo: (id: number, refreshRemote?: boolean) => Promise<void>
  refreshCurrentWork: () => void
  stopRandomWarm: () => void
  queueRandomWarm: () => void
  disposeFeed: () => void
  clearRatings: () => void
  invalidateFilterCatalogue: () => void
  invalidateWorkCache: () => void
  observeCatalogueData: (revision: number | undefined) => void
  ingestBookmark: (id: number, bookmark: WorkDetail['bookmark']) => void
  refreshBookmark: (id: number) => void
  readBookmark: (id: number, force?: boolean) => Promise<unknown>
  cancelBookmarkRefresh: () => void
  resumeBookmarkPolling: () => void
  syncRecentBookmarks: () => Promise<unknown>
  queueFilterWarm: () => void
  currentRail: () => 'all' | 'recent' | 'favorites'
  nextTick: () => Promise<void>
  preloadAdjacent: (neighbors: CursorNeighbors) => void
}

export function createAppLifecycleController(ctx: LifecycleControllerContext) {
  const navigation = new LatestIntent()
  const statusRequest = new LatestIntent()
  const newContentRequest = new LatestIntent()
  let internalRoute = ''
  let newContentAgain = false
  let revealNewContent = false
  let hiddenCatalogueUpdate = false
  let toastTimer = 0
  let syncReadbackTimer = 0
  let lastKeyTime = 0
  let failedNavigation: (() => void) | null = null

  function setFailedNavigation(fn: (() => void) | null) {
    failedNavigation = fn
  }

  function message(text: string, isError = false) {
    ctx.notification.value = text
    ctx.notificationError.value = isError
    clearTimeout(toastTimer)
    toastTimer = window.setTimeout(() => {
      ctx.notification.value = ''
    }, ctx.notificationError.value ? 9000 : 5000)
  }

  function route(push: boolean) {
    const built = buildRouteTarget({
      section: ctx.section.value,
      artistId: ctx.artistId.value,
      mode: ctx.mode.value,
      scope: ctx.scope.value,
      detailOrigin: ctx.detailOrigin.value,
      originArtistId: ctx.originArtistId.value,
      galleryAnchor: ctx.galleryAnchor.value,
      pageSize: ctx.pageSize.value,
      currentWorkId: ctx.currentWork.value?.id,
      currentRevisionId: ctx.currentWork.value?.revision_id,
    })
    const target = ctx.router.resolve(built)
    if (target.fullPath === ctx.getBrowserRoute().fullPath) {
      internalRoute = ''
      return
    }
    internalRoute = target.fullPath
    void ctx.router[push ? 'push' : 'replace'](target).catch(() => {
      internalRoute = ''
    })
  }

  function cancelNavigation() {
    navigation.cancel()
    ctx.abortPreload()
    ctx.pending.value = false
    ctx.clearOpeningKey()
    ctx.desiredIndex.value = ctx.ordinaryIndex.value
    ctx.getReaderHandle()?.cancel?.()
    ctx.readerActivity.value = { phase: '', error: '' }
  }

  async function initialize(query: string, path = '/', push = false, saveHome = false, preservePosition = false) {
    ctx.cancelBookmarkRefresh()
    ctx.clearSearchTimer()
    newContentRequest.cancel()
    ctx.checkingNewContent.value = false
    newContentAgain = false
    revealNewContent = false
    ctx.cancelRailRequest()
    if (path === '/issues' || path === '/settings' || path === '/artists' || /^\/artist\/\d+$/.test(path)) {
      navigation.cancel()
      ctx.cancelInfoRequest()
      ctx.section.value = path === '/issues' ? 'issues' : path === '/settings' ? 'settings' : 'artists'
      ctx.artistId.value = path.startsWith('/artist/') ? Number(path.split('/').at(-1)) : null
      ctx.ready.value = true
      ctx.pending.value = false
      ctx.error.value = ''
      if (push) route(true)
      return
    }
    ctx.clearOpeningKey()
    ctx.invalidateOrdinaryReading()
    ctx.navigationPhase.value = '正在定位作品…'
    const savedAnchor = preservePosition && path === '/' ? ctx.anchors.get(positionKey(query)) : undefined
    const entryQuery = buildEntryQueryWithSavedAnchor(query, path, ctx.pageSize.value, savedAnchor)
    const ticket = navigation.begin()
    ctx.cancelInfoRequest()
    ctx.pending.value = true
    ctx.error.value = ''
    failedNavigation = () => {
      void initialize(query, path, push, saveHome, preservePosition)
    }
    let preparedVisit: ReadingVisit | null = null
    let preparedFeed: CursorReading | null = null
    let preparedNeighbors: CursorNeighbors | null = null
    try {
      const seed = await readLibraryEntry(entryQuery, path, ctx.pageSize.value, ctx.continuous.value, ticket.signal)
      const batch = seed.data
      const params = new URLSearchParams(seed.query)
      const match = path.match(/^\/illust\/(\d+)$/)
      let openingDetail: WorkDetail | null = null
      let openingAnchor: Anchor | null = null
      let selectedBatch: PageBatch | null = null
      if (match) {
        const id = Number(match[1])
        const revisionId = new URLSearchParams(query).get('revision_id')
        if (ctx.ordinaryReadingOrder.value === 'random' && batch.total) {
          preparedVisit = await startVisit(seed.query, ticket.signal)
          const randomNeighborsPromise = api<CursorNeighbors>(
            ordinaryRandomNeighborPath(preparedVisit.session_id, id, 0),
            { signal: ticket.signal },
          ).catch(failure => {
            if (expiredReadingVisit(failure)) {
              return api<CursorNeighbors>(url(`/api/works/${id}/cursor-neighbors`, seed.query), { signal: ticket.signal })
            }
            throw failure
          })
          ;[preparedNeighbors, openingDetail] = await Promise.all([
            randomNeighborsPromise,
            ctx.ordinaryReading.readOpening(seed.query, id, revisionId, ticket.signal),
          ])
        } else {
          ;[preparedNeighbors, openingDetail] = await Promise.all([
            api<CursorNeighbors>(url(`/api/works/${id}/cursor-neighbors`, seed.query), { signal: ticket.signal }),
            ctx.ordinaryReading.readOpening(seed.query, id, revisionId, ticket.signal),
          ])
        }
        ctx.navigationPhase.value = '正在准备图片，当前画面会保留…'
        await preparePageDisplay(openingDetail.pages[0], ticket.signal)
        openingAnchor = { work_id: id, work_index: 0, page: 0, index: 0, offset: 0 }
      } else if (path === '/flow' && batch.total) {
        if (ctx.streamReadingOrder.value === 'random') {
          preparedVisit = await startVisit(seed.query, ticket.signal)
        } else {
          preparedFeed = new CursorReading(seed.query)
        }
        selectedBatch = preparedFeed
          ? await preparedFeed.load(0, 4, ticket.signal)
          : await visitPages(preparedVisit!, ctx.streamReadingOrder.value, 0, 4, ticket.signal)
        const first = selectedBatch.items[0]
        if (!first) throw new Error('当前范围已变化，请刷新图库')
        await preparePageDisplay(first, ticket.signal)
        openingAnchor = {
          work_id: first.work_id,
          work_index: first.work_index,
          page: first.page,
          index: first.index,
          offset: 0,
        }
      }
      if (!ticket.current()) return
      releaseVisit(ctx.readingVisit.value)
      ctx.readingVisit.value = preparedVisit
      preparedVisit = null
      ctx.scope.value = seed.query
      ctx.total.value = batch.total
      ctx.totalExact.value = batch.total_exact !== false
      ctx.setCursorFeed(preparedFeed)
      ctx.ordinaryNeighbors.value = preparedNeighbors
      ctx.ordinaryCursor.value = preparedNeighbors?.anchor_cursor ?? null
      ctx.cursorExpired.value = false
      if (ctx.totalExact.value) ctx.railCounts.value[ctx.currentRail()] = batch.total
      if (saveHome) ctx.setHomeScope(query)
      ctx.section.value = 'library'
      ctx.searchText.value = params.get('q') || ''
      ctx.sortChoice.value = params.get('sort') || 'newest'
      const targetAnchor = resolveSeedAnchor(seed.anchor, seed.data, path, savedAnchor)
      const targetSeed = path === '/' ? (targetAnchor === seed.anchor ? seed : { ...seed, anchor: targetAnchor }) : null
      ctx.galleryAnchor.value = targetAnchor
      ctx.gallerySeed.value = targetSeed
      ctx.galleryOrdinalKnown.value = true
      ctx.galleryReset.value++
      ctx.mode.value = 'gallery'
      ctx.ready.value = true
      ctx.pending.value = false
      ctx.newContent.value = false
      ctx.filterOpen.value = false
      ctx.infoOpen.value = false
      ctx.activePage.value = null
      ctx.currentAnchor.value = null
      ctx.zoomPage.value = null
      if (openingAnchor) {
        ctx.initialAnchor.value = ctx.currentAnchor.value = openingAnchor
        ctx.readingEnded.value = false
        ctx.readerReset.value++
        if (openingDetail) {
          const origin = new URLSearchParams(query)
          ctx.detailOrigin.value =
            origin.get('origin') === 'artists' ? 'artists' : origin.get('origin') === 'feed' ? 'feed' : 'gallery'
          ctx.originArtistId.value = Number(origin.get('origin_artist')) || null
          const hasRandomRank = ctx.ordinaryReadingOrder.value === 'random' && preparedNeighbors?.work_index !== undefined
          ctx.ordinaryRankKnown.value = hasRandomRank
          ctx.ordinaryRound.value = hasRandomRank ? (preparedNeighbors?.round ?? 0) : 0
          const resolvedWorkIndex = hasRandomRank ? preparedNeighbors!.work_index! : openingAnchor.work_index
          if (hasRandomRank && preparedNeighbors?.total !== undefined) {
            ctx.total.value = preparedNeighbors.total
            ctx.totalExact.value = true
          }
          ctx.currentWork.value = ctx.infoWork.value = openingDetail
          ctx.ordinaryIndex.value = ctx.desiredIndex.value = resolvedWorkIndex
          ctx.galleryAnchor.value = hasRandomRank ? 0 : openingAnchor.work_index
          ctx.ingestBookmark(openingDetail.id, openingDetail.bookmark)
          ctx.refreshBookmark(openingDetail.id)
          ctx.observeCatalogueData(openingDetail.catalogue_revision)
          ctx.mode.value = 'reader'
        } else {
          ctx.mode.value = 'feed'
          ctx.flowOrdinalKnown.value = true
          ctx.infoWork.value = null
          if (selectedBatch) ctx.streamInitialOpening.value = { sessionKey: ctx.sessionKey.value, batch: selectedBatch }
        }
      }
      route(push)
      if (openingDetail && preparedNeighbors) {
        await ctx.nextTick()
        if (ticket.current()) ctx.preloadAdjacent(preparedNeighbors)
      }
    } catch (failure) {
      if (ticket.current()) {
        ctx.error.value = failure instanceof Error ? failure.message : '图库未能载入'
        ctx.pending.value = false
        const previous = new URLSearchParams(ctx.scope.value)
        ctx.searchText.value = previous.get('q') || ''
        ctx.sortChoice.value = previous.get('sort') || 'newest'
      }
    } finally {
      releaseVisit(preparedVisit)
    }
  }

  function refresh() {
    const params = new URLSearchParams(ctx.scope.value)
    params.delete('ceiling')
    params.delete('as_of')
    void initialize(params.toString())
  }

  function retryNavigation() {
    if (failedNavigation) failedNavigation()
    else refresh()
  }

  function retryReading() {
    if (ctx.error.value) retryNavigation()
    else ctx.getReaderHandle()?.retry?.()
  }

  function navigate(delta: number) {
    ctx.cancelBookmarkRefresh()
    if (ctx.zoomPage.value) return
    if (ctx.mode.value === 'feed') {
      ctx.getReaderHandle()?.navigateWork?.(delta)
    } else {
      void ctx.openWork(ctx.ordinaryIndex.value + delta)
    }
  }

  function handleKey(event: KeyboardEvent) {
    if (event.key === 'Escape' && ctx.mobileMenuOpen.value) {
      ctx.closeMobileMenu()
      return
    }
    if (
      ctx.section.value !== 'library' ||
      event.defaultPrevented ||
      event.isComposing ||
      ctx.composing.value ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      ctx.zoomPage.value ||
      ctx.mobileMenuOpen.value ||
      ctx.removePrompt.value ||
      (event.target as Element).closest('input,textarea,select,[contenteditable],[role="dialog"],[data-no-navigation]')
    ) {
      return
    }
    if (event.key === 'Escape') {
      if (ctx.infoOpen.value) ctx.infoOpen.value = false
      else if (ctx.filterOpen.value) ctx.filterOpen.value = false
      else if (ctx.mode.value !== 'gallery') ctx.gallery()
      return
    }
    if (ctx.infoOpen.value || ctx.streamPanelOpen.value) return
    if (ctx.mode.value !== 'gallery' && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
      event.preventDefault()
      if (event.repeat && Date.now() - lastKeyTime < 160) return
      lastKeyTime = Date.now()
      navigate(event.key === 'ArrowLeft' ? -1 : 1)
    } else if (ctx.mode.value !== 'gallery' && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
      event.preventDefault()
      if (event.repeat && Date.now() - lastKeyTime < 160) return
      lastKeyTime = Date.now()
      ctx.getReaderHandle()?.stepPage?.(event.key === 'ArrowUp' ? -1 : 1)
    } else if (ctx.mode.value !== 'gallery' && ['PageUp', 'PageDown'].includes(event.key)) {
      event.preventDefault()
      ctx.getReaderHandle()?.scrollBy?.((event.key === 'PageUp' ? -1 : 1) * window.innerHeight * 0.7)
    } else if (
      ctx.mode.value !== 'gallery' &&
      (event.key === ' ' || event.code === 'Space') &&
      activeUgoira.value?.ready &&
      activeUgoira.value.frameCount > 1 &&
      !(event.target as Element).closest('button,a,input,textarea,select,[contenteditable]')
    ) {
      event.preventDefault()
      activeUgoira.value.togglePlay()
    }
  }

  function applyFreshScope(data: GalleryBatch) {
    const params = new URLSearchParams(ctx.scope.value)
    params.set('ceiling', String(data.ceiling))
    params.set('as_of', data.as_of)
    ctx.galleryAnchor.value = 0
    ctx.galleryReset.value++
    ctx.total.value = data.total
    ctx.totalExact.value = data.total_exact !== false
    ctx.scope.value = params.toString()
    ctx.newContent.value = false
    route(false)
  }

  async function checkForNewWorks(reveal = false) {
    if (ctx.section.value !== 'library' || !ctx.ready.value) return
    if (document.hidden) {
      hiddenCatalogueUpdate = true
      return
    }
    hiddenCatalogueUpdate = false
    revealNewContent ||= reveal
    if (ctx.checkingNewContent.value) {
      newContentAgain = true
      return
    }
    const ticket = newContentRequest.begin()
    const previousScope = ctx.scope.value
    const params = new URLSearchParams(previousScope)
    const ceiling = Number(params.get('ceiling')) || 0
    params.delete('ceiling')
    params.delete('as_of')
    ctx.checkingNewContent.value = true
    try {
      const fresh = normalizeGalleryBatch(
        await api<CursorGalleryBatch>(url('/api/library/cursor', params.toString(), { limit: 1, compact: 1 }), {
          signal: ticket.signal,
        }),
      )
      if (!ticket.current() || ctx.scope.value !== previousScope) return
      if (hasNewWorks(fresh, ceiling, ctx.total.value)) ctx.newContent.value = true
      if (
        ctx.mode.value === 'gallery' &&
        (revealNewContent || (ctx.newContent.value && !ctx.pending.value && ctx.getGalleryViewHandle()?.isAtBeginning?.()))
      ) {
        revealNewContent = false
        applyFreshScope(fresh)
      }
    } catch {
      if (ticket.current() && revealNewContent) {
        revealNewContent = false
        message('暂时无法查看新作品，当前位置已保留', true)
      }
    } finally {
      if (ticket.current()) {
        ctx.checkingNewContent.value = false
        if (newContentAgain) {
          newContentAgain = false
          void checkForNewWorks()
        }
      }
    }
  }

  function archiveUpdated() {
    ctx.clearRatings()
    ctx.invalidateFilterCatalogue()
    ctx.invalidateWorkCache()
    ctx.invalidateOrdinaryReading()
    ctx.refreshCurrentWork()
    if (ctx.mode.value === 'feed' && ctx.infoOpen.value && ctx.infoWork.value) void ctx.loadInfo(ctx.infoWork.value.id, false)
    void checkForNewWorks()
  }

  function catalogueVisibilityChanged() {
    if (document.hidden) {
      clearTimeout(syncReadbackTimer)
      ctx.stopRandomWarm()
      ctx.cancelBookmarkRefresh()
    } else {
      ctx.invalidateWorkCache()
      const activeId = ctx.section.value === 'library' && ctx.mode.value !== 'gallery'
        ? ctx.activePage.value?.work_id || ctx.currentWork.value?.id
        : undefined
      void ctx.syncRecentBookmarks().then(result => {
        if (!activeId || document.hidden) return
        if ((result as { scheduled?: unknown } | null)?.scheduled) {
          clearTimeout(syncReadbackTimer)
          syncReadbackTimer = window.setTimeout(() => {
            if (document.hidden) return
            const currentId = ctx.activePage.value?.work_id || ctx.currentWork.value?.id
            if (ctx.section.value === 'library' && ctx.mode.value !== 'gallery' && currentId === activeId) {
              void ctx.readBookmark(activeId, true).catch(() => undefined)
            }
          }, 1500)
        }
      }).catch(() => undefined)
      ctx.resumeBookmarkPolling()
      if (activeId) ctx.refreshBookmark(activeId)
      ctx.queueRandomWarm()
      if (hiddenCatalogueUpdate) void checkForNewWorks()
    }
  }

  function foreground() {
    void ctx.loadScopes()
    ctx.queueFilterWarm()
    ctx.resumeBookmarkPolling()
    if (hiddenCatalogueUpdate) void checkForNewWorks()
    if (ctx.section.value === 'library' && ctx.mode.value !== 'gallery') {
      const id = ctx.activePage.value?.work_id || ctx.currentWork.value?.id
      if (id) ctx.refreshBookmark(id)
    }
  }

  function handleBrowserRouteChange(fullPath: string, path: string) {
    if (fullPath === internalRoute) {
      internalRoute = ''
      return
    }
    const popQuery = fullPath.slice(path.length).replace(/^\?/, '')
    if (
      shouldReturnToCachedGallery({
        browserPath: path,
        browserQuery: popQuery,
        ready: ctx.ready.value,
        section: ctx.section.value,
        mode: ctx.mode.value,
        cursorExpired: ctx.cursorExpired.value,
        currentScope: ctx.scope.value,
      })
    ) {
      ctx.gallery(false)
      return
    }
    void initialize(popQuery, path, false, false, path === '/')
  }

  async function mount() {
    try {
      document.body.dataset.theme = localStorage.getItem('pixiv-local-theme') === 'light' ? 'light' : 'dark'
    } catch {
      document.body.dataset.theme = 'dark'
    }
    try {
      ctx.sidebarCollapsed.value = localStorage.getItem('pixiv-local-sidebar-collapsed') === '1'
    } catch {
      /* optional preference */
    }
    try {
      ctx.setHomeScope(localStorage.getItem('pixiv-local-home-scope') || '')
    } catch {
      /* optional */
    }
    if (location.pathname === '/' && location.search) ctx.setHomeScope(location.search.replace(/^\?/, ''))
    try {
      const status = await api<StartupStatusProbe>('/api/startup')
      if (status.state !== 'ready') {
        ctx.startup.value = status
        return
      }
    } catch {
      /* A normal connection failure remains visible in the library. */
    }
    try {
      const defaults = await api<{ page_size: number; pagination_mode: string }>('/api/status')
      if ([50, 100, 200, 500].includes(defaults.page_size)) ctx.pageSize.value = defaults.page_size
      ctx.continuous.value = defaults.pagination_mode === 'scroll'
      const savedSize = localStorage.getItem('pixiv-local-page-size')
      if (savedSize === 'scroll') ctx.continuous.value = true
      else if (savedSize && [50, 100, 200, 500].includes(Number(savedSize))) {
        ctx.continuous.value = false
        ctx.pageSize.value = Number(savedSize)
      }
      const savedOrders = loadReadingOrders()
      ctx.ordinaryReadingOrder.value = savedOrders.ordinary
      ctx.streamReadingOrder.value = savedOrders.stream
    } catch {
      /* Defaults do not block local browsing. */
    }
    void ctx.loadScopes()
    void initialize(location.pathname === '/' && !location.search ? ctx.homeScope.value : location.search, location.pathname)
    window.addEventListener('keydown', handleKey)
    window.addEventListener('focus', foreground)
    window.addEventListener('archive-updated', archiveUpdated)
    document.addEventListener('visibilitychange', catalogueVisibilityChanged)
  }

  function unmount() {
    ctx.disposeFeed()
    ctx.abortPreload()
    navigation.cancel()
    ctx.cancelInfoRequest()
    statusRequest.cancel()
    newContentRequest.cancel()
    ctx.cancelRailRequest()
    clearTimeout(toastTimer)
    clearTimeout(syncReadbackTimer)
    ctx.clearSearchTimer()
    window.removeEventListener('keydown', handleKey)
    window.removeEventListener('focus', foreground)
    window.removeEventListener('archive-updated', archiveUpdated)
    document.removeEventListener('visibilitychange', catalogueVisibilityChanged)
  }

  return {
    applyFreshScope,
    archiveUpdated,
    beginNavigation: () => navigation.begin(),
    beginStatusRequest: () => statusRequest.begin(),
    cancelNavigation,
    catalogueVisibilityChanged,
    checkForNewWorks,
    foreground,
    handleBrowserRouteChange,
    handleKey,
    initialize,
    message,
    mount,
    navigate,
    refresh,
    retryNavigation,
    retryReading,
    route,
    setFailedNavigation,
    unmount,
  }
}
