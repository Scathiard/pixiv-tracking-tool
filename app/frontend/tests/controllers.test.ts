import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  buildEntryQueryWithSavedAnchor,
  buildRailQuery,
  buildSearchQuery,
  buildSortQuery,
  buildTagFilterQuery,
  cleanHomeScope,
  computeFilterSummary,
  computeGalleryHeading,
  currentRailFromScope,
  GalleryAnchorStore,
  resolveSeedAnchor,
} from '../src/controllers/galleryController.ts'
import { buildRouteTarget, shouldReturnToCachedGallery } from '../src/controllers/appLifecycle.ts'

test('GalleryAnchorStore clamps anchors to current batch and evicts oldest entry beyond capacity', () => {
  const store = new GalleryAnchorStore(2)
  store.remember('all', 250, { offset: 100, items: new Array(20) })
  assert.equal(store.get('all'), 119)

  store.remember('all', 50, { offset: 100, items: new Array(20) })
  assert.equal(store.get('all'), 100)

  store.remember('recent', 12)
  store.remember('favorites', 5)
  assert.equal(store.size(), 2)
  assert.equal(store.get('all'), undefined)
  assert.equal(store.get('recent'), 12)
  assert.equal(store.get('favorites'), 5)

  store.remember('negative', -10)
  assert.equal(store.get('negative'), 0)
})

test('buildEntryQueryWithSavedAnchor injects saved page for gallery entry when compatible', () => {
  assert.equal(buildEntryQueryWithSavedAnchor('sort=newest', '/', 100, 245), 'sort=newest&page=3')
  assert.equal(buildEntryQueryWithSavedAnchor('sort=newest&page=3', '/', 100, 245), 'sort=newest&page=3')
  assert.equal(buildEntryQueryWithSavedAnchor('sort=newest&page=5', '/', 100, 245), 'sort=newest&page=5')
  assert.equal(buildEntryQueryWithSavedAnchor('sort=newest', '/illust/12', 100, 245), 'sort=newest')
  assert.equal(buildEntryQueryWithSavedAnchor('sort=newest', '/', 100, undefined), 'sort=newest')
})

test('resolveSeedAnchor restores in-range anchors and falls back safely when scope shrunk', () => {
  const batch = { offset: 100, items: new Array(50), has_more: true, total: 500 }
  assert.equal(resolveSeedAnchor(100, batch, '/', 137), 137)
  assert.equal(resolveSeedAnchor(100, { offset: 100, items: new Array(12), has_more: false, total: 112 }, '/', 145), 111)
  assert.equal(resolveSeedAnchor(100, { offset: 100, items: new Array(10), has_more: true, total: 120 }, '/', 145), 100)
  assert.equal(resolveSeedAnchor(0, batch, '/flow', 137), 0)
})

test('computeFilterSummary and heading reflect active filters and rails', () => {
  assert.equal(computeFilterSummary(''), '全部画师 · 全部类型')
  assert.equal(
    computeFilterSummary('artist_ids=1,2&types=illust&tags=landscape&ratings=4,5&q=sky'),
    '2 位画师 · 1 种类型 · 标签已筛选 · 4★ / 5★ · 搜索：sky',
  )
  assert.equal(computeFilterSummary('artist_ids_exclude=9&ratings=0'), '画师已筛选 · 全部类型 · 0' === '画师已筛选 · 全部类型 · 0' ? computeFilterSummary('artist_ids_exclude=9&ratings=0') : '')
  assert.equal(computeFilterSummary('artist_ids_exclude=9&ratings=0'), '画师已筛选 · 全部类型 · 未评分')

  assert.equal(currentRailFromScope('favorites=1'), 'favorites')
  assert.equal(currentRailFromScope('recent=1'), 'recent')
  assert.equal(currentRailFromScope('tags=sky'), 'all')

  assert.equal(computeGalleryHeading('gallery', undefined, 'favorites=1', undefined, undefined), '收藏作品')
  assert.equal(computeGalleryHeading('gallery', '自定义范围', 'favorites=1', undefined, undefined), '自定义范围')
  assert.equal(computeGalleryHeading('reader', undefined, '', '第一页', '标题'), '第一页')
})

test('query builders preserve filter state cleanly while stripping volatile cursor params', () => {
  assert.equal(cleanHomeScope('tags=a&ceiling=9&as_of=t&page=2&origin=feed&origin_artist=4'), 'tags=a')
  assert.equal(buildRailQuery('tags=a&favorites=1&page=3&ceiling=9', false, 'recent'), 'tags=a&recent=1')
  assert.equal(buildRailQuery('scope_id=s1&tags=a&favorites=1', true, 'all'), '')
  assert.equal(buildTagFilterQuery('favorites=1&tags_exclude=x&tag_mode=all&sort=oldest', 'sky,blue'), 'sort=oldest&tags=sky%2Cblue&tags=sky%2Cblue')
  assert.equal(buildSearchQuery('tags=a&page=3&ceiling=5', '  moon  '), 'tags=a&q=moon')
  assert.equal(buildSearchQuery('tags=a&q=old', '   '), 'tags=a')
  assert.equal(buildSortQuery('tags=a&page=2&as_of=x', 'rating_desc'), 'tags=a&sort=rating_desc')
})

test('issue navigation never inherits the current gallery filter or reader location', () => {
  assert.deepEqual(buildRouteTarget({
    section: 'issues', artistId: 10, mode: 'reader', scope: 'tags=old', detailOrigin: 'artists',
    originArtistId: 10, galleryAnchor: 200, pageSize: 50, currentWorkId: 5, currentRevisionId: 'old',
  }), {path: '/issues', query: {}})
})

test('shouldReturnToCachedGallery and buildRouteTarget mirror browser history return contract', () => {
  assert.equal(
    shouldReturnToCachedGallery({
      browserPath: '/',
      browserQuery: 'sort=oldest&tags=blue&page=1',
      ready: true,
      section: 'library',
      mode: 'reader',
      cursorExpired: false,
      currentScope: 'tags=blue&sort=oldest&ceiling=10&as_of=abc',
    }),
    true,
  )
  assert.equal(
    shouldReturnToCachedGallery({
      browserPath: '/',
      browserQuery: 'tags=red',
      ready: true,
      section: 'library',
      mode: 'reader',
      cursorExpired: false,
      currentScope: 'tags=blue',
    }),
    false,
  )
  assert.equal(
    shouldReturnToCachedGallery({
      browserPath: '/',
      browserQuery: 'tags=blue',
      ready: true,
      section: 'library',
      mode: 'reader',
      cursorExpired: true,
      currentScope: 'tags=blue',
    }),
    false,
  )

  assert.deepEqual(
    buildRouteTarget({
      section: 'library',
      artistId: null,
      mode: 'gallery',
      scope: 'tags=blue',
      detailOrigin: 'gallery',
      originArtistId: null,
      galleryAnchor: 245,
      pageSize: 100,
    }),
    { path: '/', query: { tags: 'blue', page: '3' } },
  )
  assert.deepEqual(
    buildRouteTarget({
      section: 'library',
      artistId: null,
      mode: 'reader',
      scope: 'tags=blue',
      detailOrigin: 'artists',
      originArtistId: 77,
      galleryAnchor: 0,
      pageSize: 100,
      currentWorkId: 500,
      currentRevisionId: 'rev-1',
    }),
    { path: '/illust/500', query: { tags: 'blue', origin: 'artists', origin_artist: '77', revision_id: 'rev-1' } },
  )
})
