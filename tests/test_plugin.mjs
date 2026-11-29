import assert from 'node:assert/strict'
import test from 'node:test'
import { homedir } from 'node:os'
import { join } from 'node:path'
import plugin from '../integrations/opencode/index.js'

test('OpenCode v2 plugin switches provider before prompt and leaves prompt unchanged on direct route', async () => {
  process.env.HERMES_HOME = '/nonexistent-hermes-home-for-test'
  process.env.JEV_ROUTER_STATE = join(homedir(), '.hermes', 'cache', 'scratch', 'jev-router-plugin-test-state.json')
  delete process.env.OPENROUTER_API_KEY
  let callback, switched, logged
  const context = {
    options: { subscriptionModel: 'verified-openai-model' },
    session: {
      async hook(kind, handler) { assert.equal(kind, 'prompt'); callback = handler; return { dispose() {} } },
      async switchModel(args) { switched = args },
    },
    app: { async log(args) { logged = args } },
  }
  const cleanup = await plugin.setup(context)
  const event = { sessionID: 'test-plugin-session', prompt: { text: 'Hello there' }, metadata: {} }
  await callback(event)
  assert.equal(logged, undefined)
  assert.deepEqual(switched, { sessionID: 'test-plugin-session', model: { providerID: 'openai', id: 'verified-openai-model' } })
  assert.equal(event.prompt.text, 'Hello there')
  assert.equal(event.metadata.jevRouter.route, 'subscription')
  await cleanup()
})
