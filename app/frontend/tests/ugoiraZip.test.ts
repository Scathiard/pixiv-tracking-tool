import { test } from 'node:test'
import assert from 'node:assert/strict'
import { deflateRawSync } from 'node:zlib'
import { extractZipEntries, mimeForFrame } from '../src/state/ugoiraZip.ts'

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff
  for (const byte of bytes) {
    crc ^= byte
    for (let i = 0; i < 8; i++) {
      crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0)
    }
  }
  return (crc ^ 0xffffffff) >>> 0
}

function buildTestZip(items: Array<{ name: string; data: Uint8Array; method: 0 | 8 }>): ArrayBuffer {
  const localParts: Uint8Array[] = []
  const centralParts: Uint8Array[] = []
  let offset = 0

  for (const item of items) {
    const nameBytes = new TextEncoder().encode(item.name)
    const payload = item.method === 8 ? new Uint8Array(deflateRawSync(item.data)) : item.data
    const crc = crc32(item.data)

    const local = new Uint8Array(30 + nameBytes.length + payload.length)
    const lv = new DataView(local.buffer)
    lv.setUint32(0, 0x04034b50, true)
    lv.setUint16(4, 20, true)
    lv.setUint16(8, item.method, true)
    lv.setUint32(14, crc, true)
    lv.setUint32(18, payload.length, true)
    lv.setUint32(22, item.data.length, true)
    lv.setUint16(26, nameBytes.length, true)
    local.set(nameBytes, 30)
    local.set(payload, 30 + nameBytes.length)
    localParts.push(local)

    const central = new Uint8Array(46 + nameBytes.length)
    const cv = new DataView(central.buffer)
    cv.setUint32(0, 0x02014b50, true)
    cv.setUint16(4, 20, true)
    cv.setUint16(6, 20, true)
    cv.setUint16(10, item.method, true)
    cv.setUint32(16, crc, true)
    cv.setUint32(20, payload.length, true)
    cv.setUint32(24, item.data.length, true)
    cv.setUint16(28, nameBytes.length, true)
    cv.setUint32(42, offset, true)
    central.set(nameBytes, 46)
    centralParts.push(central)

    offset += local.length
  }

  const cdOffset = offset
  const cdSize = centralParts.reduce((sum, part) => sum + part.length, 0)
  const eocd = new Uint8Array(22)
  const ev = new DataView(eocd.buffer)
  ev.setUint32(0, 0x06054b50, true)
  ev.setUint16(8, items.length, true)
  ev.setUint16(10, items.length, true)
  ev.setUint32(12, cdSize, true)
  ev.setUint32(16, cdOffset, true)

  const total = cdOffset + cdSize + eocd.length
  const out = new Uint8Array(total)
  let pos = 0
  for (const part of [...localParts, ...centralParts, eocd]) {
    out.set(part, pos)
    pos += part.length
  }
  return out.buffer
}

test('extractZipEntries unpacks STORE and DEFLATE entries accurately', async () => {
  const frame0 = new Uint8Array([1, 2, 3, 4, 5, 6, 7])
  const frame1 = new TextEncoder().encode('hello-ugoira-deflate-payload-repeated-repeated')
  const archive = buildTestZip([
    { name: '000000.jpg', data: frame0, method: 0 },
    { name: '000001.png', data: frame1, method: 8 },
  ])

  const entries = await extractZipEntries(archive)
  assert.deepEqual([...entries.keys()], ['000000.jpg', '000001.png'])
  assert.deepEqual(entries.get('000000.jpg'), frame0)
  assert.deepEqual(entries.get('000001.png'), frame1)
})

test('mimeForFrame identifies common frame image types', () => {
  assert.equal(mimeForFrame('000000.JPG'), 'image/jpeg')
  assert.equal(mimeForFrame('000001.png'), 'image/png')
  assert.equal(mimeForFrame('000002.webp'), 'image/webp')
  assert.equal(mimeForFrame('000003.gif'), 'image/gif')
})
