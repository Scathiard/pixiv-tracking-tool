const EOCD_SIGNATURE = 0x06054b50
const CENTRAL_SIGNATURE = 0x02014b50
const LOCAL_SIGNATURE = 0x04034b50

const textDecoder = new TextDecoder('utf-8')

async function inflateRaw(compressed: Uint8Array): Promise<Uint8Array> {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('当前浏览器不支持解压动图帧压缩流')
  }
  const copy = new Uint8Array(compressed.byteLength)
  copy.set(compressed)
  const stream = new Blob([copy.buffer]).stream().pipeThrough(new DecompressionStream('deflate-raw'))
  const inflated = await new Response(stream).arrayBuffer()
  return new Uint8Array(inflated)
}

export function mimeForFrame(filename: string): string {
  const lower = filename.toLowerCase()
  if (lower.endsWith('.png')) return 'image/png'
  if (lower.endsWith('.webp')) return 'image/webp'
  if (lower.endsWith('.gif')) return 'image/gif'
  return 'image/jpeg'
}

/**
 * Extract all file entries from an in-memory Pixiv ugoira ZIP archive.
 * Supports STORE (method 0) and DEFLATE (method 8).
 */
export async function extractZipEntries(buffer: ArrayBuffer): Promise<Map<string, Uint8Array>> {
  const view = new DataView(buffer)
  const minOffset = Math.max(0, buffer.byteLength - 22 - 65535)
  let eocdOffset = -1
  for (let pos = buffer.byteLength - 22; pos >= minOffset; pos--) {
    if (view.getUint32(pos, true) === EOCD_SIGNATURE) {
      eocdOffset = pos
      break
    }
  }
  if (eocdOffset < 0) throw new Error('无效的动图原包（未找到 ZIP 目录）')

  const totalEntries = view.getUint16(eocdOffset + 10, true)
  const cdOffset = view.getUint32(eocdOffset + 16, true)
  const entries = new Map<string, Uint8Array>()

  let cursor = cdOffset
  for (let i = 0; i < totalEntries; i++) {
    if (cursor + 46 > buffer.byteLength || view.getUint32(cursor, true) !== CENTRAL_SIGNATURE) {
      throw new Error('动图原包索引已损坏')
    }
    const method = view.getUint16(cursor + 10, true)
    const compressedSize = view.getUint32(cursor + 20, true)
    const nameLen = view.getUint16(cursor + 28, true)
    const extraLen = view.getUint16(cursor + 30, true)
    const commentLen = view.getUint16(cursor + 32, true)
    const localOffset = view.getUint32(cursor + 42, true)
    const filename = textDecoder.decode(new Uint8Array(buffer, cursor + 46, nameLen))
    cursor += 46 + nameLen + extraLen + commentLen

    if (!filename || filename.endsWith('/')) continue
    if (localOffset + 30 > buffer.byteLength || view.getUint32(localOffset, true) !== LOCAL_SIGNATURE) {
      throw new Error(`动图帧 ${filename} 文件头损坏`)
    }
    const localNameLen = view.getUint16(localOffset + 26, true)
    const localExtraLen = view.getUint16(localOffset + 28, true)
    const dataStart = localOffset + 30 + localNameLen + localExtraLen
    const dataEnd = dataStart + compressedSize
    if (dataEnd > buffer.byteLength) {
      throw new Error(`动图帧 ${filename} 数据截断`)
    }

    const raw = new Uint8Array(buffer, dataStart, compressedSize)
    if (method === 0) {
      const copy = new Uint8Array(compressedSize)
      copy.set(raw)
      entries.set(filename, copy)
    } else if (method === 8) {
      entries.set(filename, await inflateRaw(raw))
    } else {
      throw new Error(`不支持的动图压缩格式 (${method})`)
    }
  }
  return entries
}
