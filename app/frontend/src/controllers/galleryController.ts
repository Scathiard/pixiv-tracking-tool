import { ref } from 'vue'
import { api, url } from '../api.ts'
import { LatestIntent } from '../interaction.ts'
import { freshLibraryQuery, positionKey } from '../positions.ts'
import { writeTagValues } from '../state/filterSelection.ts'
import type { GallerySeed } from '../state/libraryEntry.ts'
import { builtinScopes, scopeFilters, scopeQuery, type BuiltinScope, type SavedScope } from '../state/savedScopes.ts'
import type { OrdinaryTarget } from '../state/ordinaryReading.ts'
import type { Section, GalleryBatch, Mode, WorkCard } from '../types.ts'

export class GalleryAnchorStore {
  private readonly anchors = new Map<string, number>()
  private readonly maxEntries: number

  constructor(maxEntries = 48) {
    this.maxEntries = maxEntries
  }

  get(key: string): number | undefined {
    return this.anchors.get(key)
  }

  remember(key: string, rawAnchor: number, batch?: { offset: number; items: readonly unknown[] } | null): void {
    const anchor = batch
      ? Math.max(batch.offset, Math.min(rawAnchor, batch.offset + Math.max(0, batch.items.length - 1)))
      : rawAnchor
    this.anchors.set(key, Math.max(0, anchor))
    if (this.anchors.size > this.maxEntries) {
      const oldest = this.anchors.keys().next().value
      if (oldest !== undefined) this.anchors.delete(oldest)
    }
  }

  delete(key: string): void {
    this.anchors.delete(key)
  }

  clear(): void {
    this.anchors.clear()
  }

  size(): number {
    return this.anchors.size
  }
}

export function buildEntryQueryWithSavedAnchor(
  query: string,
  path: string,
  pageSize: number,
  savedAnchor: number | undefined,
): string {
  if (savedAnchor === undefined || path !== '/') return query
  const entryParams = new URLSearchParams(query)
  const savedPage = Math.floor(savedAnchor / pageSize) + 1
  if (!entryParams.has('page') || Number(entryParams.get('page')) === savedPage) {
    entryParams.set('page', String(savedPage))
    return entryParams.toString()
  }
  return query
}

export function resolveSeedAnchor(
  seedAnchor: number,
  batch: Pick<GalleryBatch, 'offset' | 'items' | 'has_more' | 'total'>,
  path: string,
  savedAnchor: number | undefined,
): number {
  let targetAnchor = seedAnchor
  if (savedAnchor !== undefined && path === '/' && batch.items.length) {
    const first = batch.offset
    const last = first + batch.items.length - 1
    if (savedAnchor >= first && (savedAnchor <= last || !batch.has_more)) {
      targetAnchor = Math.max(first, Math.min(savedAnchor, last))
    } else {
      targetAnchor = Math.max(first, Math.min(savedAnchor, batch.total > 0 ? batch.total - 1 : first))
      if (targetAnchor > last) targetAnchor = seedAnchor
    }
  }
  return targetAnchor
}

export function computeGalleryHeading(
  mode: Mode,
  selectedScopeName: string | undefined,
  scopeQueryText: string,
  activePageTitle: string | undefined,
  currentWorkTitle: string | undefined,
): string {
  if (mode !== 'gallery') return activePageTitle || currentWorkTitle || '阅览'
  if (selectedScopeName) return selectedScopeName
  const params = new URLSearchParams(scopeQueryText)
  if (params.has('favorites')) return '收藏作品'
  if (params.has('recent')) return '最近存入'
  return '我的图库'
}

export function computeFilterSummary(scopeQueryText: string): string {
  const params = new URLSearchParams(scopeQueryText)
  const labels = [
    params.has('artist_ids')
      ? `${params.get('artist_ids')?.split(',').filter(Boolean).length || 0} 位画师`
      : params.has('artist_ids_exclude')
        ? '画师已筛选'
        : '全部画师',
    params.has('types') ? `${params.get('types')?.split(',').filter(Boolean).length || 0} 种类型` : '全部类型',
  ]
  if (params.has('tags') || params.has('tags_exclude')) labels.push('标签已筛选')
  if (params.has('ratings')) {
    labels.push(
      (params.get('ratings') || '')
        .split(',')
        .filter(Boolean)
        .map(n => (n === '0' ? '未评分' : n + '★'))
        .join(' / ') || '未选星级',
    )
  }
  if (params.has('q')) labels.push(`搜索：${params.get('q')}`)
  return labels.join(' · ')
}

export function currentRailFromScope(scopeQueryText: string): 'all' | 'recent' | 'favorites' {
  const params = new URLSearchParams(scopeQueryText)
  return params.has('favorites') ? 'favorites' : params.has('recent') ? 'recent' : 'all'
}

export function cleanHomeScope(query: string): string {
  const params = new URLSearchParams(query)
  for (const name of ['ceiling', 'as_of', 'page', 'offset', 'limit', 'page_offset', 'mode', 'origin', 'origin_artist']) {
    params.delete(name)
  }
  return params.toString()
}

export function buildRailQuery(baseScope: string, hasSelectedScope: boolean, rail: 'all' | 'recent' | 'favorites'): string {
  const params = new URLSearchParams(hasSelectedScope ? '' : baseScope)
  for (const name of ['ceiling', 'as_of', 'page', 'favorites', 'recent']) params.delete(name)
  if (rail !== 'all') params.set(rail, '1')
  return params.toString()
}

export function buildTagFilterQuery(homeScope: string, tag: string): string {
  const params = new URLSearchParams(homeScope)
  params.delete('ceiling')
  params.delete('as_of')
  params.delete('favorites')
  params.delete('recent')
  params.delete('tags_exclude')
  params.delete('tag_mode')
  params.delete('scope_id')
  writeTagValues(params, [tag])
  return params.toString()
}

export function buildSearchQuery(scopeQueryText: string, searchText: string): string {
  const params = new URLSearchParams(scopeQueryText)
  for (const name of ['ceiling', 'as_of', 'page']) params.delete(name)
  if (searchText.trim()) params.set('q', searchText.trim())
  else params.delete('q')
  return params.toString()
}

export function buildSortQuery(scopeQueryText: string, sortChoice: string): string {
  const params = new URLSearchParams(scopeQueryText)
  for (const name of ['ceiling', 'as_of', 'page']) params.delete(name)
  params.set('sort', sortChoice)
  return params.toString()
}

export interface Ref<T> {
  value: T
}

export interface GalleryControllerContext {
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
  total: Ref<number>
  totalExact: Ref<boolean>
  cursorExpired: Ref<boolean>
  railCounts: Ref<{ all: number | null; recent: number | null; favorites: number | null }>
  scopes: Ref<SavedScope[]>
  selectedScope: { readonly value: SavedScope | undefined }
  editingScope: Ref<SavedScope | 'new' | null>
  deletingScope: Ref<SavedScope | null>
  editorIndex: { readonly value: number }
  filterOpen: Ref<boolean>
  infoOpen: Ref<boolean>
  activePage: Ref<unknown | null>
  currentWork: Ref<unknown | null>
  infoWork: Ref<unknown | null>
  zoomPage: Ref<unknown | null>
  galleryAnchor: Ref<number>
  galleryReset: Ref<number>
  pageSize: Ref<number>
  gallerySeed: Ref<GallerySeed | null>
  galleryOrdinalKnown: Ref<boolean>
  ordinaryRankKnown: Ref<boolean>
  getGallerySnapshot: () => { offset: number; items: readonly unknown[] } | null | undefined
  writeJson: <T>(path: string, body: unknown, method?: string) => Promise<T>
  message: (text: string, isError?: boolean) => void
  closeMobileMenu: () => void
  route: (push: boolean) => void
  initialize: (query: string, path?: string, push?: boolean, saveHome?: boolean, preservePosition?: boolean) => Promise<void>
  openWork: (index: number, push?: boolean, selectedRevision?: string | null, identity?: OrdinaryTarget) => Promise<void>
  enterFeed: (push?: boolean, fromCurrent?: boolean) => Promise<void>
  cancelNavigation: () => void
  cancelBookmarkRefresh: () => void
  abortPreload: () => void
  cancelInfoRequest: () => void
}

export function createGalleryController(ctx: GalleryControllerContext) {
  const anchors = new GalleryAnchorStore()
  const railRequest = new LatestIntent()
  let searchTimer = 0

  function clearSearchTimer() {
    clearTimeout(searchTimer)
    searchTimer = 0
  }

  function cancelRailRequest() {
    railRequest.cancel()
  }

  function rememberGalleryAnchor(explicitIndex?: number, force = false) {
    if (!force && (ctx.section.value !== 'library' || ctx.mode.value !== 'gallery')) return
    const key = positionKey(ctx.scope.value)
    const batch = force || ctx.mode.value !== 'gallery' ? null : ctx.getGallerySnapshot()
    const raw = explicitIndex ?? ctx.galleryAnchor.value
    anchors.remember(key, raw, batch)
  }

  async function updateRailCounts(query: string) {
    const ticket = railRequest.begin()
    try {
      const counts = await api<{ all: number; recent: number; favorites: number; total: number }>(
        url('/api/library/counts', query),
        { signal: ticket.signal },
      )
      if (ticket.current()) {
        ctx.railCounts.value = counts
        ctx.total.value = counts.total
        ctx.totalExact.value = true
      }
    } catch {
      /* Counters are optional while the library itself remains usable. */
    }
  }

  const hiddenBuiltins = ref<BuiltinScope[] | null>(null)
  const savingBuiltins = ref(false)

  async function loadScopes() {
    const before = ctx.scopes.value
    const previousHidden = hiddenBuiltins.value
    try {
      const result = await api<{ items: SavedScope[]; hidden_builtins?: BuiltinScope[] }>('/api/library/scopes')
      if (before === ctx.scopes.value) ctx.scopes.value = result.items
      if (!savingBuiltins.value && previousHidden === hiddenBuiltins.value) {
        hiddenBuiltins.value = result.hidden_builtins ?? []
      }
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '范围读取失败', true)
    }
  }

  async function setBuiltinHidden(id: BuiltinScope, hide: boolean) {
    const current = hiddenBuiltins.value
    if (!current || savingBuiltins.value || current.includes(id) === hide) return
    const hidden = builtinScopes.map(item => item.id).filter(key => key === id ? hide : current.includes(key))
    savingBuiltins.value = true
    try {
      const result = await ctx.writeJson<{hidden_builtins: BuiltinScope[]}>('/api/library/scopes/builtins', {hidden}, 'PUT')
      hiddenBuiltins.value = result.hidden_builtins
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '侧栏范围保存失败', true)
    } finally {
      savingBuiltins.value = false
    }
  }

  function editFilter(item: SavedScope | 'new' | null = null) {
    ctx.closeMobileMenu()
    ctx.editingScope.value = item
    ctx.filterOpen.value = true
  }

  function openScope(item: SavedScope, flow = false) {
    ctx.closeMobileMenu()
    rememberGalleryAnchor()
    const nextQuery = scopeQuery(item.filters, item.id)
    anchors.delete(positionKey(nextQuery))
    void ctx.initialize(nextQuery, flow ? '/flow' : '/', true, true)
  }

  async function saveScope(name: string, query: string) {
    const source = ctx.editingScope.value
    const id = source && source !== 'new' ? source.id : undefined
    const result = await ctx.writeJson<{ item: SavedScope; items: SavedScope[] }>('/api/library/scopes', {
      id,
      name,
      filters: scopeFilters(query),
    })
    ctx.scopes.value = result.items
    ctx.filterOpen.value = false
    ctx.editingScope.value = null
    ctx.message('已保存范围')
    openScope(result.item)
  }

  async function moveScope(delta: number) {
    const i = ctx.editorIndex.value
    const j = i + delta
    if (i < 0 || j < 0 || j >= ctx.scopes.value.length) return
    const ids = ctx.scopes.value.map(item => item.id)
    ids.splice(j, 0, ids.splice(i, 1)[0]!)
    try {
      const result = await ctx.writeJson<{ items: SavedScope[] }>('/api/library/scopes/order', { ids }, 'PUT')
      ctx.scopes.value = result.items
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '顺序保存失败', true)
      void loadScopes()
    }
  }

  async function deleteScope() {
    const item = ctx.deletingScope.value
    if (!item) return
    try {
      const result = await api<{ items: SavedScope[] }>(`/api/library/scopes/${item.id}`, { method: 'DELETE' })
      const wasSelected = ctx.selectedScope.value?.id === item.id
      ctx.scopes.value = result.items
      ctx.deletingScope.value = null
      if (wasSelected) {
        anchors.delete('all')
        void ctx.initialize('', '/', true, true)
      }
      ctx.message('已删除范围')
    } catch (failure) {
      ctx.message(failure instanceof Error ? failure.message : '删除范围失败', true)
    }
  }

  function setHomeScope(query: string) {
    ctx.homeScope.value = cleanHomeScope(query)
    try {
      localStorage.setItem('pixiv-local-home-scope', ctx.homeScope.value)
    } catch {
      /* optional */
    }
  }

  function galleryFocused(index: number) {
    ctx.galleryAnchor.value = index
  }

  function galleryPage(index: number) {
    if (Math.floor(ctx.galleryAnchor.value / ctx.pageSize.value) !== index) {
      ctx.galleryAnchor.value = index * ctx.pageSize.value
    }
    ctx.route(false)
  }

  function filter(query: string) {
    rememberGalleryAnchor()
    anchors.delete(positionKey(query))
    void ctx.initialize(query, '/', true, true)
  }

  function galleryTotal(count: number, exact: boolean) {
    ctx.total.value = count
    ctx.totalExact.value = exact
  }

  function recoveredGallery(seed: GallerySeed) {
    ctx.galleryOrdinalKnown.value = false
    ctx.scope.value = seed.query
    ctx.galleryAnchor.value = seed.anchor
    ctx.gallerySeed.value = seed
    ctx.galleryReset.value++
    ctx.total.value = seed.data.total
    ctx.totalExact.value = seed.data.total_exact !== false
    ctx.route(false)
  }

  function changeRail(rail: 'all' | 'recent' | 'favorites') {
    rememberGalleryAnchor()
    const nextQuery = buildRailQuery(ctx.scope.value, Boolean(ctx.selectedScope.value), rail)
    anchors.delete(positionKey(nextQuery))
    void ctx.initialize(nextQuery, '/', true, true)
  }

  function openFromGallery(index: number, work: WorkCard) {
    ctx.galleryAnchor.value = index
    rememberGalleryAnchor(index)
    ctx.ordinaryRankKnown.value = ctx.galleryOrdinalKnown.value
    ctx.detailOrigin.value = 'gallery'
    void ctx.openWork(index, true, undefined, {
      id: work.id,
      cursor: work.cursor,
      revision_id: work.revision_id,
    })
  }

  function tagFilter(tag: string) {
    rememberGalleryAnchor()
    const nextQuery = buildTagFilterQuery(ctx.homeScope.value, tag)
    anchors.delete(positionKey(nextQuery))
    void ctx.initialize(nextQuery, '/', true, true)
  }

  function currentRail() {
    return currentRailFromScope(ctx.scope.value)
  }

  function search() {
    if (ctx.composing.value) return
    clearSearchTimer()
    searchTimer = window.setTimeout(() => {
      rememberGalleryAnchor()
      const nextQuery = buildSearchQuery(ctx.scope.value, ctx.searchText.value)
      anchors.delete(positionKey(nextQuery))
      void ctx.initialize(nextQuery, '/', false, true)
    }, 280)
  }

  function sort() {
    rememberGalleryAnchor()
    const nextQuery = buildSortQuery(ctx.scope.value, ctx.sortChoice.value)
    anchors.delete(positionKey(nextQuery))
    void ctx.initialize(nextQuery, '/', true, true)
  }

  function showArtists(id: number | null = null) {
    rememberGalleryAnchor()
    clearSearchTimer()
    ctx.abortPreload()
    ctx.cancelNavigation()
    cancelRailRequest()
    ctx.cancelInfoRequest()
    ctx.pending.value = false
    ctx.error.value = ''
    ctx.section.value = 'artists'
    ctx.artistId.value = id
    ctx.filterOpen.value = false
    ctx.infoOpen.value = false
    ctx.route(true)
  }

  function showSettings(destination: 'settings' | 'issues' = 'settings') {
    rememberGalleryAnchor()
    clearSearchTimer()
    ctx.abortPreload()
    ctx.cancelNavigation()
    cancelRailRequest()
    ctx.cancelInfoRequest()
    ctx.pending.value = false
    ctx.error.value = ''
    ctx.section.value = destination
    ctx.filterOpen.value = false
    ctx.infoOpen.value = false
    ctx.route(true)
  }

  function openArtistGallery(id: number) {
    rememberGalleryAnchor()
    ctx.detailOrigin.value = 'gallery'
    ctx.originArtistId.value = null
    const params = new URLSearchParams({ artist_ids: String(id), sort: ctx.sortChoice.value })
    void ctx.initialize(params.toString(), '/', true, false, true)
  }

  async function artistWorks(id: number) {
    rememberGalleryAnchor()
    ctx.detailOrigin.value = 'artists'
    ctx.originArtistId.value = id
    const params = new URLSearchParams({ artist_ids: String(id), sort: ctx.sortChoice.value })
    await ctx.initialize(params.toString(), '/', true, false, true)
  }

  async function artistWork(id: number, workId: number) {
    await artistWorks(id)
    if (ctx.section.value !== 'library' || new URLSearchParams(ctx.scope.value).get('artist_ids') !== String(id)) return
    ctx.ordinaryRankKnown.value = false
    await ctx.openWork(0, true, undefined, { id: workId })
  }

  function gallery(push = true) {
    ctx.cancelBookmarkRefresh()
    if (ctx.ready.value && ctx.section.value === 'library' && ctx.mode.value !== 'gallery' && !ctx.cursorExpired.value) {
      ctx.abortPreload()
      ctx.cancelNavigation()
      ctx.pending.value = false
      ctx.error.value = ''
      ctx.activePage.value = null
      ctx.currentWork.value = null
      ctx.infoWork.value = null
      ctx.infoOpen.value = false
      ctx.filterOpen.value = false
      ctx.gallerySeed.value = null
      const savedAnchor = anchors.get(positionKey(ctx.scope.value))
      if (savedAnchor !== undefined) ctx.galleryAnchor.value = savedAnchor
      ctx.galleryReset.value++
      ctx.mode.value = 'gallery'
      ctx.route(push)
      return
    }
    const targetQuery = ctx.section.value === 'library' ? ctx.scope.value : ctx.homeScope.value
    const preserve = ctx.section.value === 'library' && !ctx.cursorExpired.value
    void ctx.initialize(freshLibraryQuery(targetQuery, !preserve), '/', push, false, preserve)
  }

  function backFromDetail() {
    if (ctx.detailOrigin.value === 'artists') {
      showArtists(ctx.originArtistId.value)
      return
    }
    if (ctx.detailOrigin.value === 'feed') {
      void ctx.enterFeed()
      return
    }
    gallery()
  }

  function brandHome() {
    ctx.detailOrigin.value = 'gallery'
    anchors.delete(positionKey(ctx.homeScope.value))
    void ctx.initialize(freshLibraryQuery(ctx.homeScope.value, true), '/', true)
  }

  return {
    anchors,
    artistWork,
    artistWorks,
    backFromDetail,
    brandHome,
    cancelRailRequest,
    changeRail,
    clearSearchTimer,
    currentRail,
    deleteScope,
    editFilter,
    filter,
    gallery,
    galleryFocused,
    galleryPage,
    galleryTotal,
    hiddenBuiltins,
    savingBuiltins,
    setBuiltinHidden,
    loadScopes,
    moveScope,
    openArtistGallery,
    openFromGallery,
    openScope,
    recoveredGallery,
    rememberGalleryAnchor,
    saveScope,
    search,
    setHomeScope,
    showArtists,
    showSettings,
    sort,
    tagFilter,
    updateRailCounts,
  }
}
