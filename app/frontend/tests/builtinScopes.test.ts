import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createGalleryController, type GalleryControllerContext} from '../src/controllers/galleryController.ts'
import {builtinScopes} from '../src/state/savedScopes.ts'

function gallery(writeJson: Function, message = () => {}) {
  return createGalleryController({
    scope: {value: 'favorites=1'}, scopes: {value: []}, writeJson, message,
    initialize: () => assert.fail('changing visibility must not navigate'),
  } as unknown as GalleryControllerContext)
}

test('both entrances restore the same saved state without leaving the active range', async t => {
  let saved: string[] = []
  t.mock.method(globalThis, 'fetch', async () => Response.json({items: [], hidden_builtins: saved}))
  const write = async (url: string, body: {hidden: string[]}, method: string) => {
    assert.equal(url, '/api/library/scopes/builtins')
    assert.equal(method, 'PUT')
    saved = body.hidden
    return {hidden_builtins: saved}
  }
  const first = gallery(write), second = gallery(write)
  assert.deepEqual(builtinScopes.map(item => item.id), ['recent', 'favorites'])
  await first.loadScopes()
  await first.setBuiltinHidden('favorites', true)
  assert.equal(first.currentRail(), 'favorites')
  await first.setBuiltinHidden('recent', true)
  assert.deepEqual(saved, ['recent', 'favorites'])
  await second.loadScopes()
  assert.deepEqual(second.hiddenBuiltins.value, saved)
  await second.setBuiltinHidden('recent', false)
  assert.deepEqual(second.hiddenBuiltins.value, ['favorites'])
  await first.loadScopes()
  assert.deepEqual(first.hiddenBuiltins.value, ['favorites'])
  await first.setBuiltinHidden('favorites', false)
  assert.deepEqual(saved, [])
})

test('a delayed scope response cannot undo a successful hide', async t => {
  const pending = Promise.withResolvers<Response>()
  t.mock.method(globalThis, 'fetch', () => pending.promise)
  const view = gallery(async () => ({hidden_builtins: ['recent']}))
  view.hiddenBuiltins.value = []
  const reading = view.loadScopes()
  await view.setBuiltinHidden('recent', true)
  pending.resolve(Response.json({items: [], hidden_builtins: []}))
  await reading
  assert.deepEqual(view.hiddenBuiltins.value, ['recent'])
})

test('failed save leaves the previous appearance and enables retry', async t => {
  const message = t.mock.fn()
  const view = gallery(async () => { throw new Error('offline') }, message)
  view.hiddenBuiltins.value = ['recent']
  await view.setBuiltinHidden('recent', false)
  assert.deepEqual(view.hiddenBuiltins.value, ['recent'])
  assert.equal(view.savingBuiltins.value, false)
  assert.deepEqual(message.mock.calls[0].arguments, ['offline', true])
})
