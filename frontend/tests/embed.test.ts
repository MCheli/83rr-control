// Unit tests for the kiosk page framed by the ambient display (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { embedFromQuery, embedMessage } from '../app/utils/embed.ts'

test('privacy comes from the URL', () => {
  assert.deepEqual(embedFromQuery({ privacy: '1' }), { privacy: true, visible: true })
  assert.deepEqual(embedFromQuery({ privacy: ['true'] }), { privacy: true, visible: true })
  assert.deepEqual(embedFromQuery({ privacy: '0' }), { privacy: false, visible: true })
  assert.deepEqual(embedFromQuery({}), { privacy: false, visible: true })
})

test('the parent frame turns privacy and the render loop on and off', () => {
  const s = embedFromQuery({})
  assert.deepEqual(embedMessage(s, { type: 'privacy', value: true }, true), { privacy: true, visible: true })
  assert.deepEqual(embedMessage(s, { type: 'visible', value: false }, true), { privacy: false, visible: false })
})

test('anything else is ignored', () => {
  const s = embedFromQuery({})
  assert.equal(embedMessage(s, { type: 'privacy', value: true }, false), null, 'not from the parent')
  assert.equal(embedMessage(s, { type: 'privacy', value: 'yes' }, true), null)
  assert.equal(embedMessage(s, { type: 'other', value: true }, true), null)
  assert.equal(embedMessage(s, 'privacy', true), null)
  assert.equal(embedMessage(s, null, true), null)
})
