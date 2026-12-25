<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, write } from './api'
import { LatestIntent } from './interaction'
import type { IssueCounts, Section } from './types'
import { archiveNotice, archiveStatus, localAssetReason, sourceInaccessible, sourceNotice, sourceStatusLabel, type Anchor, type Mode, type PageData, type PageLoader, type WorkDetail } from './types'
import { observeCatalogueData, queueCatalogueUpdate } from './state/catalogue'
import { warmFilterCatalogue, invalidateFilterCatalogue, disposeFilterCatalogue } from './state/filterCatalogue'
import { invalidateWorkCache, workDetail, workPath } from './state/workCache'
import { type CursorNeighbors } from './state/ordinaryReading'
import { type ReadingVisit, type ReadingOrder } from './state/reading'
import { type StreamInitialOpening } from './state/streamReader'
import { type GallerySeed } from './state/libraryEntry'
import { observeVisibleViewport } from './state/viewport'
import FilterPanel from './FilterPanel.vue'
import GalleryView from './GalleryView.vue'
import PageReader from './PageReader.vue'
import StreamReader from './StreamReader.vue'
import StreamChrome from './components/StreamChrome.vue'
import TaskPanel from './TaskPanel.vue'
import ZoomView from './ZoomView.vue'
import ArtistsView from './views/ArtistsView.vue'
import IssuesView from './views/IssuesView.vue'
import SettingsView from './views/SettingsView.vue'
import UpgradeView, { type StartupStatus } from './views/UpgradeView.vue'
import BookmarkButton from './components/BookmarkButton.vue'
import TagLabel from './components/TagLabel.vue'
import StarRating from './components/StarRating.vue'
import MediaScrubber from './components/MediaScrubber.vue'
import HandModeButton from './components/HandModeButton.vue'
import { createLiveScrubController } from './state/scrubber'
import { activeUgoira } from './state/activeUgoira'
import { readerHand } from './state/handMode'
import { builtinScopes, scopeQuery, type SavedScope } from './state/savedScopes'
import RestrictionBadge from './components/RestrictionBadge.vue'
import Icon from './components/Icon.vue'
import BrandMark from './components/BrandMark.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import { bookmarkState, ingestBookmark, refreshBookmark, readBookmark, cancelBookmarkRefresh, resumeBookmarkPolling, syncBookmark, syncRecentBookmarks, addBookmark, onBookmarkMessage } from './state/bookmarks'
import { computeFilterSummary, computeGalleryHeading, createGalleryController } from './controllers/galleryController.ts'
import { createReaderController } from './controllers/readerController.ts'
import { createFeedController } from './controllers/feedController.ts'
import { createAppLifecycleController } from './controllers/appLifecycle.ts'

const mode = ref<Mode>('gallery'), scope = ref(''), ready = ref(false), pending = ref(false), total = ref(0)
const handMode = readerHand.value
const section = ref<Section>('library'), artistId = ref<number | null>(null)
const issueCounts = ref<IssueCounts | null>(null)
const issueView = ref<InstanceType<typeof IssuesView> | null>(null)
const summaryRequest = new LatestIntent()
let issueTimer = 0
async function refreshIssues() {
  if (!ready.value || document.hidden) return
  if (section.value === 'issues') {
    summaryRequest.cancel()
    return issueView.value?.load()
  }
  const ticket = summaryRequest.begin()
  try {
    const result = await api<{counts: IssueCounts}>('/api/issues/summary', {signal: ticket.signal})
    if (ticket.current()) issueCounts.value = result.counts
  } catch {
    if (ticket.current()) issueCounts.value = null
  }
}
function scheduleIssues() {
  if (!issueTimer) issueTimer = window.setTimeout(() => { issueTimer = 0; void refreshIssues() }, 800)
}
watch([ready, section], ([active, page], [wasReady]) => {
  if (page === 'issues') summaryRequest.cancel()
  else if (active && (!wasReady || page === 'settings')) void refreshIssues()
})
const startup = ref<StartupStatus | null>(null)
function upgraded() { window.location.reload() }
const detailOrigin = ref<'gallery' | 'feed' | 'artists'>('gallery'), originArtistId = ref<number | null>(null)
const homeScope = ref(''), searchText = ref(''), sortChoice = ref('newest')
const railCounts = ref<{all: number | null; recent: number | null; favorites: number | null}>({all: null, recent: null, favorites: null})
const router = useRouter(), browserRoute = useRoute()
const composing = ref(false)
const filterOpen = ref(false), infoOpen = ref(false), notification = ref(''), error = ref(''), newContent = ref(false)
const scopes = ref<SavedScope[]>([])
const editingScope = ref<SavedScope | 'new' | null>(null)
const deletingScope = ref<SavedScope | null>(null)
const hidingBuiltin = ref<typeof builtinScopes[number] | null>(null)
const selectedScope = computed(() => {
  const id = new URLSearchParams(scope.value).get('scope_id')
  return id ? scopes.value.find(entry => entry.id === id) : undefined
})
const editorQuery = computed(() => editingScope.value && editingScope.value !== 'new'
  ? scopeQuery(editingScope.value.filters) : scope.value)
const editorIndex = computed(() => typeof editingScope.value === 'object' && editingScope.value
  ? scopes.value.findIndex(item => item.id === (editingScope.value as SavedScope).id) : -1)
const ratingSaves = ref(new Set<number>())
const recentRatings = ref(new Map<number, number>())
const sidebarCollapsed = ref(false), mobileMenuOpen = ref(false), notificationError = ref(false)
const mobileMenuButton = ref<HTMLButtonElement | null>(null)
const removePrompt = ref(false)
const galleryAnchor = ref(0), galleryReset = ref(0), readerReset = ref(0), pageSize = ref(100), ordinaryIndex = ref(0), desiredIndex = ref(0)
const continuous = ref(false)
const gallerySeed = ref<GallerySeed | null>(null)
const readingVisit = ref<ReadingVisit | null>(null)
const ordinaryReadingOrder = ref<ReadingOrder>('sequential')
const streamReadingOrder = ref<ReadingOrder>('sequential')
const flowOrdinalKnown = ref(true)
const readingEnded = ref(false), totalExact = ref(true), cursorExpired = ref(false)
const galleryOrdinalKnown = ref(true), ordinaryRankKnown = ref(false), ordinaryRound = ref(0)
const ordinaryCursor = ref<string | null>(null), ordinaryNeighbors = ref<CursorNeighbors | null>(null)
const galleryView = ref<InstanceType<typeof GalleryView> | null>(null), checkingNewContent = ref(false)
const currentWork = ref<WorkDetail | null>(null), infoWork = ref<WorkDetail | null>(null), activePage = ref<PageData | null>(null)
const initialAnchor = ref<Anchor | null>(null), currentAnchor = ref<Anchor | null>(null), zoomPage = ref<PageData | null>(null)
const streamPanelOpen = ref(false)
const reader = ref<InstanceType<typeof PageReader> | InstanceType<typeof StreamReader> | null>(null), taskPanel = ref<InstanceType<typeof TaskPanel> | null>(null)
const navigationPhase = ref('正在定位作品…'), readerActivity = ref({phase: '', error: ''})
const streamInitialOpening = ref<StreamInitialOpening | null>(null)
const readingActivity = computed(() => pending.value ? {phase: navigationPhase.value, error: ''} : error.value ? {phase: '', error: error.value} : readerActivity.value)
const sessionKey = computed(() => mode.value + ':' + (mode.value === 'reader' ? currentWork.value?.id : '') + ':' + scope.value + ':' + readerReset.value)
const heading = computed(() => computeGalleryHeading(mode.value, selectedScope.value?.name, scope.value, activePage.value?.title, currentWork.value?.title))
const filterSummary = computed(() => computeFilterSummary(scope.value))
const activeOrdinaryUgoira = computed(() => {
  const current = activeUgoira.value
  if (!currentWork.value || currentWork.value.type !== 'ugoira' || !current || !current.ready || current.frameCount <= 1) return null
  if (current.workId !== currentWork.value.id) return null
  return current
})

function closeMobileMenu() { const wasOpen = mobileMenuOpen.value; mobileMenuOpen.value = false; if (wasOpen) void nextTick(() => mobileMenuButton.value?.focus()) }
function queueFilterWarm() {
  // Warm on demand when the user interacts with the filter panel rather than
  // saturating slow links (e.g., Tailscale relay) 2.5s after opening the home page.
}

let galleryCtrl!: ReturnType<typeof createGalleryController>
let readerCtrl!: ReturnType<typeof createReaderController>
let feedCtrl!: ReturnType<typeof createFeedController>
let lifecycle!: ReturnType<typeof createAppLifecycleController>

galleryCtrl = createGalleryController({
  ready, pending, error, mode, scope, section, artistId, detailOrigin, originArtistId,
  homeScope, searchText, sortChoice, composing, total, totalExact, cursorExpired,
  railCounts, scopes, selectedScope, editingScope, deletingScope, editorIndex,
  filterOpen, infoOpen, activePage, currentWork, infoWork, zoomPage,
  galleryAnchor, galleryReset, pageSize, gallerySeed, galleryOrdinalKnown, ordinaryRankKnown,
  getGallerySnapshot: () => galleryView.value?.snapshot(),
  writeJson: (path, body, method) => write(path, body, method),
  message: (text, isError) => lifecycle.message(text, isError),
  closeMobileMenu,
  route: push => lifecycle.route(push),
  initialize: (query, path, push, saveHome, preservePosition) => lifecycle.initialize(query, path, push, saveHome, preservePosition),
  openWork: (index, push, selectedRevision, identity) => readerCtrl.openWork(index, push, selectedRevision, identity),
  enterFeed: (push, fromCurrent) => feedCtrl.enterFeed(push, fromCurrent),
  cancelNavigation: () => lifecycle.cancelNavigation(),
  cancelBookmarkRefresh,
  abortPreload: () => readerCtrl.abortPreload(),
  cancelInfoRequest: () => readerCtrl.cancelInfoRequest(),
})

readerCtrl = createReaderController({
  mode, scope, section, pending, error, total, totalExact, cursorExpired, infoOpen, filterOpen,
  removePrompt, readingEnded, navigationPhase, galleryAnchor, readerReset, ordinaryIndex,
  desiredIndex, detailOrigin, ordinaryRankKnown, ordinaryRound, ordinaryCursor, ordinaryNeighbors,
  ordinaryReadingOrder, readingVisit,
  currentWork, infoWork, activePage, initialAnchor, currentAnchor, ratingSaves, recentRatings,
  sessionKey,
  hasReadingVisit: () => Boolean(readingVisit.value),
  excludeFromReadingVisit: async id => { await write(`/api/reading-sessions/${readingVisit.value!.session_id}/exclude/${id}`, {}) },
  workPath,
  workDetail,
  invalidateWorkCache,
  observeCatalogueData,
  bookmarks: {
    state: bookmarkState,
    ingest: ingestBookmark,
    refresh: refreshBookmark,
    cancelRefresh: cancelBookmarkRefresh,
    sync: syncBookmark,
    add: addBookmark,
  },
  writeJson: (path, body, method) => write(path, body, method),
  beginNavigation: () => lifecycle.beginNavigation(),
  beginStatusRequest: () => lifecycle.beginStatusRequest(),
  setFailedNavigation: fn => lifecycle.setFailedNavigation(fn),
  clearSearchTimer: () => galleryCtrl.clearSearchTimer(),
  cancelRailRequest: () => galleryCtrl.cancelRailRequest(),
  rememberGalleryAnchor: (explicitIndex, force) => galleryCtrl.rememberGalleryAnchor(explicitIndex, force),
  route: push => lifecycle.route(push),
  message: (text, isError) => lifecycle.message(text, isError),
  showTask: operationId => taskPanel.value?.showTask(operationId),
  nextFeedIdentity: readNeighbors => feedCtrl.nextFeedIdentity(readNeighbors),
  continueFeedAfterRemoval: next => feedCtrl.continueFeedAfterRemoval(next),
  ensureReadingVisit: signal => feedCtrl.ensureVisit(signal),
  resetReadingVisit: visit => feedCtrl.resetVisit(visit),
})

feedCtrl = createFeedController({
  mode, scope, section, pending, error, total, cursorExpired, filterOpen, infoOpen,
  infoWork, currentWork, activePage, initialAnchor, currentAnchor, readingVisit,
  streamReadingOrder, ordinaryReadingOrder, flowOrdinalKnown, readingEnded, readerReset, navigationPhase,
  readerActivity, streamInitialOpening, sessionKey,
  beginNavigation: () => lifecycle.beginNavigation(),
  setFailedNavigation: fn => lifecycle.setFailedNavigation(fn),
  rememberGalleryAnchor: (explicitIndex, force) => galleryCtrl.rememberGalleryAnchor(explicitIndex, force),
  clearSearchTimer: () => galleryCtrl.clearSearchTimer(),
  cancelRailRequest: () => galleryCtrl.cancelRailRequest(),
  route: push => lifecycle.route(push),
  message: (text, isError) => lifecycle.message(text, isError),
  ingestBookmark,
  refreshBookmark,
  loadInfo: (id, refreshRemote) => readerCtrl.loadInfo(id, refreshRemote),
})

lifecycle = createAppLifecycleController({
  ready, pending, error, mode, scope, section, artistId, detailOrigin, originArtistId,
  homeScope, searchText, sortChoice, composing, sidebarCollapsed, mobileMenuOpen,
  filterOpen, infoOpen, removePrompt, streamPanelOpen, newContent, checkingNewContent,
  total, totalExact, cursorExpired, railCounts, notification, notificationError, startup,
  pageSize, continuous, galleryAnchor, galleryReset, gallerySeed, galleryOrdinalKnown,
  ordinaryRankKnown, ordinaryRound, ordinaryIndex, desiredIndex, ordinaryCursor, ordinaryNeighbors,
  readerReset, readingVisit, ordinaryReadingOrder, streamReadingOrder, flowOrdinalKnown, readingEnded, navigationPhase,
  readerActivity, currentWork, infoWork, activePage, initialAnchor, currentAnchor, zoomPage,
  streamInitialOpening, sessionKey, router,
  getBrowserRoute: () => browserRoute,
  getReaderHandle: () => reader.value,
  getGalleryViewHandle: () => galleryView.value,
  anchors: galleryCtrl.anchors,
  ordinaryReading: readerCtrl.ordinaryReading,
  invalidateOrdinaryReading: () => readerCtrl.invalidateOrdinaryReading(),
  abortPreload: () => readerCtrl.abortPreload(),
  clearOpeningKey: () => readerCtrl.clearOpeningKey(),
  cancelInfoRequest: () => readerCtrl.cancelInfoRequest(),
  clearSearchTimer: () => galleryCtrl.clearSearchTimer(),
  cancelRailRequest: () => galleryCtrl.cancelRailRequest(),
  setCursorFeed: feed => feedCtrl.setCursorFeed(feed),
  setHomeScope: query => galleryCtrl.setHomeScope(query),
  loadScopes: () => galleryCtrl.loadScopes(),
  closeMobileMenu,
  openWork: index => readerCtrl.openWork(index),
  gallery: push => galleryCtrl.gallery(push),
  loadInfo: (id, refreshRemote) => readerCtrl.loadInfo(id, refreshRemote),
  refreshCurrentWork: () => readerCtrl.refreshCurrentWork(),
  stopRandomWarm: () => feedCtrl.stopRandomWarm(),
  queueRandomWarm: () => feedCtrl.queueRandomWarm(),
  disposeFeed: () => feedCtrl.dispose(),
  clearRatings: () => recentRatings.value.clear(),
  invalidateFilterCatalogue,
  invalidateWorkCache,
  observeCatalogueData,
  ingestBookmark,
  refreshBookmark,
  readBookmark,
  cancelBookmarkRefresh,
  resumeBookmarkPolling,
  syncRecentBookmarks,
  queueFilterWarm,
  currentRail: () => galleryCtrl.currentRail(),
  nextTick: () => nextTick(),
  preloadAdjacent: neighbors => readerCtrl.preloadAdjacent(neighbors),
})

const {
  artistWork, artistWorks, backFromDetail, brandHome, changeRail, currentRail, deleteScope,
  editFilter, filter, gallery, galleryFocused, galleryPage, galleryTotal, moveScope,
  openArtistGallery, openFromGallery, openScope, recoveredGallery, saveScope, search,
  showArtists, showSettings, sort, tagFilter, updateRailCounts,
  hiddenBuiltins, savingBuiltins, setBuiltinHidden,
} = galleryCtrl
const visibleBuiltins = computed(() => builtinScopes.filter(item => !hiddenBuiltins.value?.includes(item.id)))
function confirmHideBuiltin() {
  if (hidingBuiltin.value) void setBuiltinHidden(hidingBuiltin.value.id, true)
  hidingBuiltin.value = null
}
const {
  bookmarkPage, bookmarkSync, changeOrdinaryOrder, hidden, loadInfo, managePage, openFolder, rateWork, remove, task,
} = readerCtrl
const { changeReadingOrder, enterFeed, recoverFeed, focused } = feedCtrl
const { cancelNavigation, checkForNewWorks, initialize, message, navigate, retryNavigation, retryReading } = lifecycle

const stopBookmarkMessages = onBookmarkMessage(result => message(result.text, result.kind === 'error'))
let stopViewport: (() => void) | undefined
const pageScrubber = createLiveScrubController({
  isCached: page => reader.value?.hasLoadedPage(page) ?? false,
  navigate: page => { reader.value?.scrubToPage(page) },
  remoteDebounceMs: 120,
})

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  try { localStorage.setItem('pixiv-local-sidebar-collapsed', sidebarCollapsed.value ? '1' : '0') } catch { /* optional preference */ }
}
function navHome() { closeMobileMenu(); brandHome() }
function navArtists() { closeMobileMenu(); showArtists() }
function navFeed() {
  closeMobileMenu()
  if (section.value === 'library') { if (mode.value !== 'feed') void enterFeed(true, mode.value === 'reader'); return }
  void initialize(homeScope.value, '/flow', true)
}
function navSettings() { closeMobileMenu(); showSettings() }
function navIssues() { closeMobileMenu(); showSettings('issues') }
function navRail(rail: 'all' | 'recent' | 'favorites') { closeMobileMenu(); changeRail(rail) }
function chooseTheme(theme: 'dark' | 'light', _event: MouseEvent) {
  document.body.dataset.theme = theme
  try { localStorage.setItem('pixiv-local-theme', theme) } catch { /* optional */ }
}
function changePageSize(value: string) {
  continuous.value = value === 'scroll'
  if (!continuous.value) pageSize.value = Number(value)
  try { localStorage.setItem('pixiv-local-page-size', value) } catch { /* optional preference */ }
}
function updated() { queueCatalogueUpdate() }

const streamSource = computed(() => {
  readerReset.value
  return feedCtrl.createStreamSource()
})
const loader = computed<PageLoader>(() => {
  readingVisit.value
  streamReadingOrder.value
  ordinaryReadingOrder.value
  readerReset.value // Rebind the bounded cursor loader after explicit recovery.
  if (mode.value === 'feed') return feedCtrl.createFeedLoader()
  return readerCtrl.createOrdinaryLoader()
})

watch(() => browserRoute.fullPath, () => lifecycle.handleBrowserRouteChange(browserRoute.fullPath, browserRoute.path))
watch([scope, section], () => {
  cancelBookmarkRefresh()
  ordinaryRound.value = 0
  readerCtrl.invalidateOrdinaryReading()
  feedCtrl.resetScopeState()
})
watch(mode, value => { if (value !== 'reader') readerCtrl.invalidateOrdinaryReading() })
watch(() => {
  if (!new URLSearchParams(scope.value).has('favorites')) return []
  const ids = [currentWork.value?.id, ordinaryNeighbors.value?.previous?.work_id, ordinaryNeighbors.value?.next?.work_id]
  return ids.filter((id): id is number => id !== undefined).map(id => {
    const state = bookmarkState(id)
    return {id, value: state?.value, account: state?.account_epoch}
  })
}, (current, previous) => {
  const changed = current.some(state => {
    const before = previous.find(item => item.id === state.id)
    return before && (before.account !== undefined && state.account !== before.account ||
      state.value !== before.value && (before.value !== undefined && before.value !== null || state.value === false))
  })
  if (changed) readerCtrl.invalidateOrdinaryReading()
}, {flush: 'sync'})
watch([scope, section, mode, pending, ordinaryReadingOrder, streamReadingOrder, () => readerActivity.value.phase, () => activePage.value?.work_id, () => currentWork.value?.id], () => feedCtrl.queueRandomWarm(), {flush: 'post'})
watch(sessionKey, key => { pageScrubber.cancel(); if (streamInitialOpening.value?.sessionKey !== key) streamInitialOpening.value = null })
watch([() => currentWork.value?.id, () => activePage.value?.work_id], () => pageScrubber.cancel())

onMounted(() => {
  stopViewport = observeVisibleViewport()
  window.addEventListener('archive-updated', scheduleIssues)
  window.addEventListener('task-completed', scheduleIssues)
  document.addEventListener('visibilitychange', scheduleIssues)
  void lifecycle.mount()
})
onBeforeUnmount(() => {
  clearTimeout(issueTimer)
  summaryRequest.cancel()
  window.removeEventListener('archive-updated', scheduleIssues)
  window.removeEventListener('task-completed', scheduleIssues)
  document.removeEventListener('visibilitychange', scheduleIssues)
  pageScrubber.cancel()
  stopViewport?.()
  disposeFilterCatalogue()
  stopBookmarkMessages()
  cancelBookmarkRefresh()
  lifecycle.unmount()
})
</script>
<template>
  <UpgradeView v-if="startup" :status="startup" @ready="upgraded" />
  <div v-else class="app-shell" :class="['hand-' + handMode, {'sidebar-collapsed': sidebarCollapsed, 'stream-immersive': section === 'library' && mode === 'feed'}]" :inert="zoomPage ? true : undefined">
    <header class="app-header" :class="{'is-collapsed': sidebarCollapsed, 'is-open': mobileMenuOpen}">
      <div class="mobile-head"><button ref="mobileMenuButton" class="menu-toggle" :aria-expanded="mobileMenuOpen" aria-controls="app-sidebar" :aria-label="mobileMenuOpen ? '关闭菜单' : '打开菜单'" @click="mobileMenuOpen ? closeMobileMenu() : mobileMenuOpen = true"><Icon :name="mobileMenuOpen ? 'close' : 'menu'" /></button><button class="brand" @click="navHome" aria-label="返回我的图库"><BrandMark /><span><span class="brand-pixiv">Pixiv</span>Tracker</span></button><span class="mobile-head-spacer" /></div>
      <button v-if="mobileMenuOpen" class="sidebar-scrim" aria-label="关闭菜单" @click="closeMobileMenu" />
      <div id="app-sidebar" class="sidebar-body">
        <div class="sidebar-head"><button class="brand" @click="navHome" aria-label="返回我的图库" title="返回我的图库"><BrandMark /><span class="sidebar-label"><span class="brand-pixiv">Pixiv</span>Tracker</span></button><button class="sidebar-toggle" :aria-label="sidebarCollapsed ? '展开侧栏' : '收起侧栏'" :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'" @click="toggleSidebar"><Icon :name="sidebarCollapsed ? 'right' : 'left'" /></button><button class="mobile-close" aria-label="关闭菜单" @click="closeMobileMenu"><Icon name="close" /></button></div>
        <label v-if="!sidebarCollapsed || mobileMenuOpen" class="search-field side-search"><Icon name="search" /><input v-model="searchText" type="search" placeholder="搜索作品、画师或标签" aria-label="搜索作品、画师或标签" @compositionstart="composing = true" @compositionend="composing = false; search()" @input="search"></label><button v-else class="side-search-trigger" aria-label="展开侧栏并搜索" title="搜索" @click="toggleSidebar"><Icon name="search" /></button>
        <nav class="sidebar-nav" aria-label="主导航"><button :class="{selected: section === 'library' && mode !== 'feed'}" title="作品" @click="navHome"><Icon name="grid" /><span class="sidebar-label">作品</span></button><button :class="{selected: section === 'artists'}" title="画师" @click="navArtists"><Icon name="artists" /><span class="sidebar-label">画师</span></button><button :class="{selected: section === 'library' && mode === 'feed'}" title="流式阅览" :disabled="section === 'library' && !total" @click="navFeed"><Icon name="flow" /><span class="sidebar-label">流式阅览</span></button>
          <button :class="{selected: section === 'issues'}" title="异常管理" @click="navIssues">
            <Icon name="issues" /><span class="sidebar-label">异常管理</span>
            <small v-if="issueCounts?.attention_total" class="issue-badge">{{ issueCounts.attention_total }}</small>
          </button>
          <button :class="{selected: section === 'settings'}" title="设置" @click="navSettings"><Icon name="settings" /><span class="sidebar-label">设置</span></button></nav>
        <div class="sidebar-divider" /><div class="sidebar-group-label sidebar-label">图库范围</div><nav class="sidebar-nav sidebar-scopes" aria-label="图库范围"><button :class="{selected: section === 'library' && !selectedScope && currentRail() === 'all'}" :aria-pressed="!selectedScope && currentRail() === 'all'" title="全部作品" @click="navRail('all')"><Icon name="grid" /><span class="sidebar-label">全部作品</span><small class="sidebar-label">{{ railCounts.all ?? '—' }}</small></button>
          <div v-for="item in visibleBuiltins" :key="item.id" class="saved-scope-row">
            <button class="scope-name" :class="{selected: section === 'library' && !selectedScope && currentRail() === item.id}"
              :aria-pressed="!selectedScope && currentRail() === item.id" :title="item.name" @click="navRail(item.id)">
              <Icon :name="item.icon" /><span class="sidebar-label">{{ item.name }}</span><small class="sidebar-label">{{ railCounts[item.id] ?? '—' }}</small>
            </button>
            <div class="scope-actions"><button :disabled="!hiddenBuiltins || savingBuiltins" :aria-label="'隐藏 ' + item.name"
              title="从侧栏隐藏" @click="hidingBuiltin = item"><Icon name="close" /></button></div>
          </div>
          <div v-for="item in scopes" :key="item.id" class="saved-scope-row">
            <button class="scope-name" :class="{selected: selectedScope?.id === item.id && section === 'library'}" :title="item.name" @click="openScope(item)"><Icon name="filter" /><span class="sidebar-label">{{ item.name }}</span></button>
            <div class="scope-actions"><button :aria-label="'流式阅览 ' + item.name" title="流式阅览" @click="openScope(item, true)"><Icon name="play" /></button><button :aria-label="'编辑 ' + item.name" title="编辑范围" @click="editFilter(item)">✎</button><button :aria-label="'删除 ' + item.name" title="删除范围" @click="deletingScope = item"><Icon name="close" /></button></div>
          </div>
          <button class="scope-add" title="添加范围" aria-label="添加范围" @click="editFilter('new')"><Icon name="plus" /><span class="sidebar-label">添加范围</span></button></nav>
      </div>
    </header>
    <TaskPanel ref="taskPanel" @updated="updated" />
    <template v-if="section === 'library'">
      <template v-if="mode === 'gallery'">
        <div class="gallery-layout" :inert="mobileMenuOpen ? true : undefined">
          <main class="gallery-main"><div class="gallery-controls"><div class="gallery-heading"><h1>{{ heading }}</h1><span>{{ totalExact ? total + ' 件' : '数量按需统计' }} </span><button class="text-link" title="按需遍历当前筛选，计算精确数量及侧栏统计" @click="updateRailCounts(scope)">统计数量</button><button v-if="newContent" class="text-link new-work-entry" :disabled="checkingNewContent" @click="checkForNewWorks(true)">有新作品，查看</button></div><div class="gallery-control-actions"><select v-model="sortChoice" aria-label="图库排序" @change="sort"><option value="newest">最新投稿</option><option value="oldest">最早投稿</option><option value="added">最近存入</option><option value="title">作品名称</option><option value="rating_desc">评分从高到低</option><option value="rating_asc">评分从低到高</option></select><button class="softbtn" :aria-expanded="filterOpen" :title="filterSummary" @pointerenter="warmFilterCatalogue()" @focus="warmFilterCatalogue()" @click="editFilter()"><Icon name="filter" />筛选</button><button class="check-button" aria-label="检查新作品" @click="task('check')"><Icon name="refresh" /><span>检查新作品</span></button></div></div>
            <div v-if="filterSummary !== '全部画师 · 全部类型'" class="active-filters"><span>{{ filterSummary }}</span><button class="text-link" @click="editFilter()">调整</button></div>
            <div v-if="error" class="notice error" role="alert">{{ error }} <button @click="retryNavigation">{{ cursorExpired ? '重新定位后继续' : '重试' }}</button></div>
            <div v-if="pending" class="gallery-navigation-status" role="status">{{ navigationPhase }} <button @click="cancelNavigation">取消</button></div>
            <GalleryView v-if="ready" ref="galleryView" :query="scope" :start-index="galleryAnchor" :reset-key="galleryReset" :page-size="pageSize" :continuous="continuous" :initial-batch="gallerySeed" :exact-total="totalExact ? total : undefined" @seed-consumed="gallerySeed = null" @open="openFromGallery" @artist="showArtists" @message="message($event, true)" @anchor="galleryFocused" @total="galleryTotal" @recovered="recoveredGallery" @page="galleryPage" /><div v-else class="empty">{{ error ? '图库尚未载入，请重试' : '正在打开本地图库…' }}</div>
          </main></div>
      </template>
      <template v-else><main class="reader-layout" :class="{'stream-layout': mode === 'feed'}" :inert="mobileMenuOpen ? true : undefined">
        <StreamChrome v-if="mode === 'feed'" :page="activePage" :rating="activePage && (recentRatings.get(activePage.work_id) ?? activePage.rating ?? 0) || 0" :rating-busy="!!activePage && ratingSaves.has(activePage.work_id)" @rate="rateWork" :order="streamReadingOrder" :total="total" :total-exact="totalExact" :ordinal-known="flowOrdinalKnown" :activity="readingActivity" :ended="readingEnded" :inactive="infoOpen" @back="gallery()" @order="changeReadingOrder" @artist="openArtistGallery" @tag="tagFilter" @manage="activePage && managePage(activePage)" @navigate="navigate" @scrub="pageScrubber.scrub($event)" @scrub-end="pageScrubber.commit($event)" @message="message($event, true)" @retry="retryReading" @cancel="error = ''; cancelNavigation()" @panel="streamPanelOpen = $event">
          <StreamReader ref="reader" :loader="streamSource.loader" :prepare-neighbor="streamSource.prepareNeighbor" :commit-source="streamSource.commit" :preload-paused="pending" :initial-opening="streamInitialOpening" :session-key="sessionKey" :initial="initialAnchor" :inactive="streamPanelOpen || infoOpen || removePrompt" @focus="focused" @activity="readerActivity = $event" @recover="recoverFeed" @navigate="navigate" />
        </StreamChrome>
        <div v-if="mode !== 'feed' && readingEnded" class="empty reading-finished"><p>已到当前范围末尾</p><button @click="gallery()">返回图库</button></div><div v-if="mode !== 'feed'" class="reader-stage"><Transition name="work"><PageReader v-if="!readingEnded" :key="sessionKey" ref="reader" mode="reader" :loader="loader" :session-key="sessionKey" :initial="initialAnchor" :inactive="!!zoomPage" @focus="focused" @activity="readerActivity = $event" @recover="recoverFeed" @navigate="navigate" @artist="openArtistGallery" @zoom="zoomPage = $event" @bookmark="bookmarkPage" @manage="managePage">
          <template #before><div v-if="mode === 'reader' && currentWork" class="detail-head"><div class="detail-nav"><button class="detail-back" @click="backFromDetail"><Icon name="left" />{{ detailOrigin === 'artists' ? '返回画师' : detailOrigin === 'feed' ? '返回流式阅览' : '返回图库' }}</button><div class="detail-nav-tools"><span>{{ ordinaryRankKnown && totalExact ? ordinaryIndex + 1 + ' / ' + total : '当前范围阅览' }}</span><select class="detail-order" :value="ordinaryReadingOrder" aria-label="阅览顺序" @change="changeOrdinaryOrder(($event.target as HTMLSelectElement).value)"><option value="sequential">顺序</option><option value="random">随机</option></select><HandModeButton /></div>
            </div><div class="detail-title-row"><h1>{{ currentWork.title }}</h1><RestrictionBadge :value="currentWork.x_restrict" /><span class="detail-badge">{{ currentWork.type === 'ugoira' ? '动图' : currentWork.type === 'manga' ? '漫画' : '插画' }}</span><span v-if="currentWork.display_page_count > 1" class="detail-badge">{{ currentWork.display_page_count }} 页</span></div><div class="detail-meta"><span>画师：<button class="text-link" @click="openArtistGallery(currentWork.artist_id)">{{ currentWork.artist_name }}</button></span><span v-if="currentWork.posted_at">发布于 {{ currentWork.posted_at.slice(0, 10) }}</span></div><p v-if="sourceInaccessible(currentWork.availability)" class="source-notice">{{ sourceNotice(currentWork.availability, currentWork.recovery) || sourceStatusLabel(currentWork.availability, 'work') }}</p><p v-if="archiveNotice(currentWork)" class="source-notice">{{ archiveNotice(currentWork) }}</p><div class="detail-tags"><button v-for="tag in currentWork.tags" :key="tag" class="tag" @click="tagFilter(tag)"><TagLabel :name="tag" :details="currentWork.tag_details" /></button></div><div class="detail-actions"><a class="text-link" :href="`https://www.pixiv.net/artworks/${currentWork.pixiv_id}`" target="_blank" rel="noopener noreferrer">在 Pixiv 查看 <Icon name="external" /></a><button class="softbtn" @click="openFolder(currentWork.id)"><Icon name="folder" />本地文件</button><div class="detail-action-right"><button class="softbtn" @click="infoOpen = true; loadInfo(currentWork.id)">整理作品</button></div></div></div><div v-else class="stream-head"><div><h1>流式阅览</h1><p>当前图库范围 · {{ totalExact ? total + ' 件作品' : '数量按需统计' }}</p></div><label class="reading-order">顺序 <select :value="streamReadingOrder" aria-label="流式阅览顺序" @change="changeReadingOrder(($event.target as HTMLSelectElement).value)"><option value="sequential">顺序阅览</option><option value="random">随机阅览</option></select></label><button class="softbtn" @click="gallery()"><Icon name="grid" />返回图库</button></div></template>
          <template #after><template v-if="mode === 'reader' && currentWork"><section class="detail-caption" aria-label="作品简介"><h2>作品简介</h2><div v-if="currentWork.caption" v-html="currentWork.caption" /><p v-else>{{ currentWork.caption_state === 'empty' ? '作者没有填写简介' : '尚未取得简介' }}</p></section></template><div v-else class="stream-end"><p>已到当前范围末尾</p><button @click="gallery()">返回图库</button></div></template>
        </PageReader></Transition></div>
        <aside v-if="infoOpen" class="info-panel" data-no-navigation aria-label="作品整理"><header><h2>作品整理</h2><button @click="infoOpen = false" aria-label="关闭作品整理"><Icon name="close" /></button></header><template v-if="infoWork && (mode === 'reader' || infoWork.id === activePage?.work_id)"><h3>{{ infoWork.title }}</h3><p class="muted">{{ infoWork.artist_name }}</p><p class="muted">{{ infoWork.bookmark_count ?? '—' }} 收藏 · {{ infoWork.view_count ?? '—' }} 浏览</p><div class="tags"><span v-for="tag in infoWork.tags" :key="tag"><TagLabel :name="tag" :details="infoWork.tag_details" /></span></div><div class="info-actions"><BookmarkButton v-if="mode === 'feed'" :work-id="infoWork.id" :initial="infoWork.bookmark" @message="message($event, true)" /><button @click="bookmarkSync"><Icon name="refresh" />同步收藏状态</button><button @click="task('metadata', infoWork.id)"><Icon name="refresh" />刷新作品信息</button><button @click="hidden">{{ infoWork.is_hidden ? '取消隐藏' : '隐藏此作品' }}</button><label>本地评分 <select :value="infoWork.rating" @change="rateWork(infoWork.id, Number(($event.target as HTMLSelectElement).value))" :disabled="ratingSaves.has(infoWork.id)"><option :value="0">未评分</option><option v-for="value in [1,2,3,4,5]" :key="value" :value="value">{{ value }} 星</option></select></label><button @click="task('reconcile', infoWork.id)">检查并补齐此作品</button><button v-if="infoWork.type === 'ugoira'" @click="task('backfill', infoWork.id)">补回动图原包</button><button class="danger" @click="removePrompt = true">永久删除</button></div><details v-if="infoWork.legacy_variants?.length" class="asset-detail"><summary>旧档案的同页文件</summary><div v-for="group in infoWork.legacy_variants" :key="group.page"><p>第 {{ group.page + 1 }} 页</p><p v-for="file in group.files" :key="file.name"><a v-if="file.src" :href="file.src" target="_blank" rel="noopener noreferrer">{{ file.default ? '默认显示' : '另一份' }}：{{ file.name }}</a><span v-else>{{ file.name }}（不可用）</span></p></div></details><details class="asset-detail"><summary>存档状态</summary><p>{{ archiveStatus(infoWork.archive) }}</p><p v-for="asset in infoWork.assets" :key="asset.id">{{ asset.role === 'image' ? `第 ${asset.page + 1} 页` : asset.role === 'ugoira_zip' ? '动图原包' : '播放时序' }}：{{ asset.state === 'verified' ? '已核验' : localAssetReason(asset.error) || '待核验或缺失' }}</p></details></template><p v-else>正在读取作品信息…</p></aside>
        <footer v-if="!readingEnded && mode !== 'feed'" class="reading-toolbar" :class="{'is-detail': mode === 'reader'}">
          <div v-if="readingActivity.phase || readingActivity.error" class="reading-activity" :class="{error: readingActivity.error}" role="status" aria-live="polite">
            <span>{{ readingActivity.error || readingActivity.phase }}</span><button v-if="readingActivity.error" @click="retryReading">重试</button><button v-else @click="cancelNavigation">取消</button><button v-if="readingActivity.error" @click="gallery()">返回图库</button><button v-if="readingActivity.error" @click="error = ''; reader?.cancel()">关闭</button>
          </div>
          <div class="reading-toolbar-inner">
            <template v-if="mode === 'reader'">
              <button class="softbtn reader-nav-button reader-nav-prev" aria-label="上一件作品" :disabled="!ordinaryNeighbors?.previous" @click="navigate(-1)"><Icon name="left" /><span class="reader-nav-label">上一件</span></button>
              <StarRating v-if="currentWork" :rating="recentRatings.get(currentWork.id) ?? currentWork.rating" :busy="ratingSaves.has(currentWork.id)" @change="rateWork(currentWork!.id, $event)" />
              <div class="reading-center">
                <MediaScrubber
                  v-if="activeOrdinaryUgoira"
                  playable
                  :playing="activeOrdinaryUgoira.playing"
                  :value="activeOrdinaryUgoira.frame"
                  :total="activeOrdinaryUgoira.frameCount"
                  label="动图播放进度"
                  :format-badge="(index, total) => `${index + 1}/${total}`"
                  :format-bubble="(index, total) => `第 ${index + 1} / ${total} 帧`"
                  @toggle-play="activeOrdinaryUgoira.togglePlay()"
                  @scrub-start="activeOrdinaryUgoira.beginScrub($event)"
                  @scrub="activeOrdinaryUgoira.scrubTo($event)"
                  @scrub-end="activeOrdinaryUgoira.endScrub($event)"
                />
                <MediaScrubber v-else-if="currentWork && currentWork.display_page_count > 1" :value="activePage?.page ?? 0" :total="currentWork.display_page_count" label="作品页码进度"
                  @scrub="pageScrubber.scrub($event)" @scrub-end="pageScrubber.commit($event)" />
                <div v-else class="reading-counter"><strong>{{ currentWork?.title }}</strong><small><span class="reading-work-count">{{ ordinaryRankKnown && totalExact ? ordinaryIndex + 1 + ' / ' + total + ' 件' : '当前范围阅览' }}</span><span class="reading-page-count">第 {{ (activePage?.page ?? 0) + 1 }} / {{ currentWork?.display_page_count || 1 }} 页</span></small></div>
              </div>
              <BookmarkButton v-if="currentWork" :key="currentWork.id" :work-id="currentWork.id" :initial="currentWork.bookmark" @message="message($event, true)" />
              <button class="reader-nav-button reader-nav-next" aria-label="下一件作品" :disabled="!ordinaryNeighbors?.next" @click="navigate(1)"><span class="reader-nav-label">下一件</span><Icon name="right" /></button>
            </template>
            <template v-else>
              <button class="softbtn reader-nav-button reader-nav-prev" aria-label="上一件作品" :disabled="!activePage || activePage.previous_work_index == null" @click="navigate(-1)"><Icon name="left" /><span class="reader-nav-label">上一件</span></button>
              <button class="reading-counter reading-work-info" aria-label="作品信息与整理" :title="activePage ? activePage.title + ' · 作品信息与整理' : '作品信息与整理'" :disabled="!activePage" @click="activePage && managePage(activePage)"><strong>{{ activePage?.title || '流式阅览' }}</strong><small><span class="reading-work-count">{{ flowOrdinalKnown ? (activePage?.work_index ?? 0) + 1 + ' / ' + (totalExact ? total : '未计数') + ' 件' : '当前范围阅览' }}</span><span class="reading-page-count">第 {{ (activePage?.page ?? 0) + 1 }} / {{ activePage?.page_count || 1 }} 页</span></small></button>
              <BookmarkButton v-if="activePage" :key="activePage.work_id" :work-id="activePage.work_id" :initial="activePage.bookmark" @message="message($event, true)" />
              <button class="reader-nav-button reader-nav-next" aria-label="下一件作品" :disabled="!activePage || streamReadingOrder === 'random' && total <= 1 || streamReadingOrder === 'sequential' && activePage.has_next_work === false" @click="navigate(1)"><span class="reader-nav-label">下一件</span><Icon name="right" /></button>
            </template>
          </div>
        </footer>
      </main></template>
    </template>
    <ArtistsView v-else-if="section === 'artists'" :inert="mobileMenuOpen ? true : undefined" :artist-id="artistId" :navigation-artist-id="originArtistId" :navigation-pending="pending" :navigation-error="error" @retry-navigation="retryNavigation" @works="artistWorks" @work="artistWork" @message="message" @task-queued="taskPanel?.showTask($event)" />
    <IssuesView v-else-if="section === 'issues'" ref="issueView" :inert="mobileMenuOpen ? true : undefined"
      :navigation-pending="pending" :navigation-error="error" @retry-navigation="retryNavigation"
      @counts="issueCounts = $event" @works="openArtistGallery" @read="initialize('show_hidden=1', '/illust/' + $event, true)"
      @message="message" @task-queued="taskPanel?.showTask($event)" />
    <SettingsView v-else :inert="mobileMenuOpen ? true : undefined" :gallery-mode="continuous ? 'scroll' : String(pageSize)"
      :issue-counts="issueCounts" @issues="navIssues"
      :hidden-builtins="hiddenBuiltins" :saving-builtins="savingBuiltins" @builtin="setBuiltinHidden"
      @gallery-mode="changePageSize" @task="task" @theme="chooseTheme" @message="message" />
    <Teleport to="body"><Transition name="filter-drawer"><FilterPanel v-if="filterOpen" :key="editingScope && editingScope !== 'new' ? editingScope.id : editingScope || scope"
      :query="editorQuery" :scope-name="editingScope === 'new' ? '' : editingScope?.name" :save-scope="saveScope"
      :hidden-builtins="hiddenBuiltins" :saving-builtins="savingBuiltins" @restore="setBuiltinHidden($event, false)"
      :can-move-up="editorIndex > 0" :can-move-down="editorIndex >= 0 && editorIndex < scopes.length - 1"
      @move="moveScope" @apply="filter" @close="filterOpen = false" /></Transition></Teleport>
    <div v-if="notification" class="toast" :class="{error: notificationError}" :role="notificationError ? 'alert' : 'status'">{{ notification }}<button @click="notification = ''" aria-label="关闭提示"><Icon name="close" /></button></div>
  </div>
  <ZoomView v-if="zoomPage" :page="zoomPage" @close="zoomPage = null" />
  <ConfirmDialog v-if="hidingBuiltin" title="隐藏内置范围" action="隐藏"
    :description="'从侧栏隐藏「' + hidingBuiltin.name + '」？可随时在「＋ 添加范围」或设置的「界面」中恢复。'"
    @cancel="hidingBuiltin = null" @confirm="confirmHideBuiltin" />
  <ConfirmDialog v-if="deletingScope" title="删除范围" :description="'从侧栏移除「' + deletingScope.name + '」。范围中的作品仍保存在图库。'" action="删除范围" @cancel="deletingScope = null" @confirm="deleteScope" />
  <ConfirmDialog v-if="removePrompt" title="永久删除作品" description="这会删除此作品的全部历史版本和本地文件，并阻止旧任务再次下载。" action="永久删除" danger @cancel="removePrompt = false" @confirm="remove" />
</template>

<style scoped>
.sidebar-nav .issue-badge { padding: 2px 7px; border-radius: 12px; color: var(--accent); background: var(--surface2); font-weight: 600; }
@media (min-width:761px) {
  .sidebar-collapsed .sidebar-nav button[title="异常管理"] { position: relative; }
  .sidebar-collapsed .sidebar-nav .issue-badge { position: absolute; top: -2px; right: 0; padding: 0 4px; font-size: 10px; }
}
.app-header .saved-scope-row { display: flex; min-width: 0; align-items: center; }
.app-header .scope-name { flex: 1; min-width: 0; }
.scope-name .sidebar-label { overflow: hidden; text-overflow: ellipsis; }
.scope-actions { display: flex; flex: none; }
.app-header .scope-actions button { width: 25px; height: 36px; min-height: 36px; padding: 0; justify-content: center; }
.scope-actions .icon { width: 15px; height: 15px; }
@media (hover: hover) { .saved-scope-row:not(:hover):not(:focus-within) .scope-actions { display: none; } }
.sidebar-collapsed:not(.is-open) .scope-actions { display: none; }
.reading-toolbar.is-detail .reading-toolbar-inner { grid-template-columns: var(--reader-nav-width) 44px minmax(0,1fr) 44px var(--reader-nav-width); }
.hand-left .reading-toolbar.is-detail .reading-toolbar-inner { grid-template-columns: var(--reader-nav-width) 44px minmax(0,1fr) 44px var(--reader-nav-width); }
.reading-center { min-width: 0; display: flex; align-items: center; justify-content: center; }
.reading-toolbar.is-detail .reader-nav-prev { order: 1; }
.reading-toolbar.is-detail .star-rating { order: 2; }
.reading-toolbar.is-detail .reading-center { order: 3; }
.reading-toolbar.is-detail .bookmark-button { order: 4; }
.reading-toolbar.is-detail .reader-nav-next { order: 5; }
.hand-left .reading-toolbar.is-detail .bookmark-button { order: 2; }
.hand-left .reading-toolbar.is-detail .star-rating { order: 4; }
@media (max-width: 390px) {
  .reading-toolbar.is-detail .reading-toolbar-inner { grid-template-columns: 36px 36px minmax(0,1fr) 36px 36px; gap: 2px; }
  .hand-left .reading-toolbar.is-detail .reading-toolbar-inner { grid-template-columns: 36px 36px minmax(0,1fr) 36px 36px; }
  .reading-toolbar.is-detail .reader-nav-button, .reading-toolbar.is-detail .bookmark-button, .reading-toolbar.is-detail :deep(.star-trigger) { width: 36px; min-width: 36px; padding-inline: 4px; }
}
.gallery-heading { position: relative; }
.revision-picker, .reading-order { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; color: var(--muted); font-size: 12px; }
.revision-picker { margin: 12px 0; }
.revision-picker select { max-width: 100%; }
.reading-finished { position: absolute; inset: 0; display: grid; place-content: center; gap: 16px; }
.stream-head { flex-wrap: wrap; }
.reading-work-info { display: block; text-align: center; min-height: 40px; }
.reading-work-info strong::after { content: " ···"; color: var(--muted); }
@media (max-width: 520px) { .reading-order { gap: 4px; font-size: 11px; } .reading-order select { max-width: 110px; padding: 7px; } }
.detail-nav-tools { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.detail-order { background: transparent; border: 0; box-shadow: none; padding: 6px; min-height: 40px; font-size: 12px; color: var(--text); }
.new-work-entry { position: absolute; left: 0; top: calc(100% - 1px); min-height: 16px; height: 16px; padding: 0; font-size: 10px; color: var(--muted); }
</style>
