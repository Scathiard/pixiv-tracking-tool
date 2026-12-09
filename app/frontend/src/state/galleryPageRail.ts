export const GALLERY_RAIL_PAGE_SIZE = 60

export function computeVirtualPage(
  anchorIndex: number,
  total: number,
  pageSize = GALLERY_RAIL_PAGE_SIZE,
): { current: number; totalPages: number } {
  const safeSize = Math.max(1, Math.round(pageSize))
  const safeTotal = Math.max(1, Math.round(total))
  const totalPages = Math.max(1, Math.ceil(safeTotal / safeSize))
  const clampedAnchor = Math.max(0, Math.min(safeTotal - 1, Math.round(anchorIndex)))
  const current = Math.max(1, Math.min(totalPages, Math.floor(clampedAnchor / safeSize) + 1))
  return { current, totalPages }
}

export function virtualPageStartOffset(
  targetPage: number,
  total: number,
  columns: number,
  pageSize = GALLERY_RAIL_PAGE_SIZE,
): { offset: number; anchor: number } {
  const safeSize = Math.max(1, Math.round(pageSize))
  const safeTotal = Math.max(1, Math.round(total))
  const safeCols = Math.max(1, Math.round(columns))
  const totalPages = Math.max(1, Math.ceil(safeTotal / safeSize))
  const clampedPage = Math.max(1, Math.min(totalPages, Math.round(targetPage)))
  const anchor = Math.min(safeTotal - 1, (clampedPage - 1) * safeSize)
  const offset = Math.floor(anchor / safeCols) * safeCols
  return { offset, anchor }
}

export function pointerRatioToPage(ratio: number, totalPages: number): number {
  const safePages = Math.max(1, Math.round(totalPages))
  if (!Number.isFinite(ratio)) return 1
  const clamped = Math.max(0, Math.min(1, ratio))
  return Math.max(1, Math.min(safePages, Math.round(1 + clamped * (safePages - 1))))
}
