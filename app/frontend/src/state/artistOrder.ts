export const artistSorts = {
  added_desc: '最近添加', added_asc: '最早添加', name: '名称 A–Z', custom: '自定义顺序',
}
export type ArtistSort = keyof typeof artistSorts

export function artistSortPreference(value: string | null): ArtistSort {
  return value && Object.hasOwn(artistSorts, value) ? value as ArtistSort : 'added_desc'
}

export function moveArtist<T>(rows: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= rows.length || to >= rows.length) return rows
  const result = rows.slice()
  result.splice(to, 0, result.splice(from, 1)[0]!)
  return result
}

export function dropIndex(y: number, firstTop: number, height: number, count: number) {
  return Math.max(0, Math.min(count - 1, Math.floor((y - firstTop) / height)))
}
