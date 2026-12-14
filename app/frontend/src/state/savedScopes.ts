import { readTagValues, writeTagValues } from './filterSelection.ts'

export const builtinScopes = [
  {id: 'recent', name: '最近存入', icon: 'clock'},
  {id: 'favorites', name: '收藏', icon: 'heart'},
] as const
export type BuiltinScope = typeof builtinScopes[number]['id']

export interface ScopeFilters {
  artist_ids?: number[]; artist_ids_exclude?: number[]; types?: string[]
  tags?: string[]; tags_exclude?: string[]; tag_mode?: 'any' | 'all'; ratings?: number[]
  favorites: boolean; recent: boolean; show_hidden: boolean; sort: string; q: string
  period?: string; posted_after?: string; posted_before?: string; tz_offset_minutes?: number
}
export interface SavedScope { id: string; name: string; filters: ScopeFilters }

// Only user-selected conditions belong in a saved scope. A cursor, page or
// snapshot time would make "recent" and the default gallery stop moving.
export function scopeFilters(query: string): ScopeFilters {
  const params = new URLSearchParams(query)
  const filters: ScopeFilters = {
    favorites: params.get('favorites') === '1', recent: params.get('recent') === '1',
    show_hidden: ['1', 'true'].includes(params.get('show_hidden') || ''),
    sort: params.get('sort') || 'newest', q: params.get('q')?.trim() || '',
  }
  for (const key of ['artist_ids', 'artist_ids_exclude', 'ratings'] as const) {
    if (params.has(key)) filters[key] = (params.get(key) || '').split(',').filter(Boolean).map(Number)
  }
  for (const key of ['tags', 'tags_exclude'] as const) {
    if (params.has(key)) filters[key] = readTagValues(params, key)
  }
  if (params.get('tag_mode') === 'all') filters.tag_mode = 'all'
  if (params.has('types')) filters.types = (params.get('types') || '').split(',').filter(Boolean)
  if (params.get('period')) filters.period = params.get('period')!
  if (filters.period === 'custom') {
    if (params.get('posted_after')) filters.posted_after = params.get('posted_after')!
    if (params.get('posted_before')) filters.posted_before = params.get('posted_before')!
    filters.tz_offset_minutes = Number(params.get('tz_offset_minutes') || 0)
  }
  return filters
}

export function scopeQuery(filters: ScopeFilters, id?: string): string {
  const query = new URLSearchParams()
  for (const key of ['artist_ids', 'artist_ids_exclude', 'types', 'ratings'] as const) {
    const values = filters[key]
    if (values && (values.length || key !== 'artist_ids_exclude')) query.set(key, values.join(','))
  }
  for (const key of ['tags', 'tags_exclude'] as const) {
    const values = filters[key]
    if (values && (values.length || key !== 'tags_exclude')) writeTagValues(query, values, key)
  }
  if (filters.tag_mode === 'all') query.set('tag_mode', 'all')
  for (const key of ['recent', 'favorites', 'show_hidden'] as const) if (filters[key]) query.set(key, '1')
  for (const key of ['sort', 'q', 'period', 'posted_after', 'posted_before'] as const) if (filters[key]) query.set(key, filters[key]!)
  if (filters.tz_offset_minutes != null) query.set('tz_offset_minutes', String(filters.tz_offset_minutes))
  if (id) query.set('scope_id', id)
  return query.toString()
}
