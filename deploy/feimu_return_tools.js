'use strict'

// Reuse the installed T3 CLI's scoped thread client, including its normal
// authorization checks and session cleanup. No separate login or stored token.
// The desktop CLI bundles version-specific exports. Fail closed on build drift.
const { readFileSync } = require('node:fs')
const { pathToFileURL } = require('node:url')
const { join, dirname } = require('node:path')

async function threadCall({ op, threadId, runId, message, clientRequestId, beforePosition }) {
  const dir = join(dirname(process.execPath), '../Resources/app.asar/apps/server/dist')
  const load = name => import(pathToFileURL(join(dir, name + '.mjs')))
  const { t: pkg } = await load('package-A6D00_FR')
  if (pkg.version !== '0.1.17') throw Error('unsupported T3')
  const { _: withThreadTools } = await load('thread-DCQ6vRr1')
  const { P_: none, Sl: run, jl: scoped, Hd: merge, ll: provide, dl: supply, Y: struct } =
    await load('Schema-s7Tr3pVN')
  const { t: node } = await load('NodeServices-PV4q_Zc-')
  const { t: crypto } = await load('NodeCrypto-CjTx9w0C')
  const { n: net } = await load('Net-B3xpz6At')
  const { r: fetch } = await load('FetchHttpClient-bVGUgCbE')
  const { d: level } = await load('Command-i7RCYLEM')
  const { _n: read, yn: send, xn: wait } = await load('src-6gDrsSmJ')
  if (typeof threadId !== 'string' || !threadId) throw Error('missing origin')
  const work = withThreadTools({baseDir: none(), json: true, clientLabel: 'Feimu returns'}, t => {
    switch (op) {
      case 'read':
        return t.call('t3_thread_read', {threadId, limit: 100, runLimit: 10,
          maxCharsPerItem: 20000, beforePosition}, read)
      case 'send':
        if (!/^feimu-return-fm-[0-9a-f]{16}$/.test(clientRequestId) ||
            !message?.includes(' · FM-' + clientRequestId.slice(-16))) throw Error('invalid receipt')
        return t.call('t3_thread_send', {threadId, clientRequestId, mode: 'queue', message}, send)
      case 'wait':
        if (!runId) throw Error('missing receipt')
        return t.call('t3_thread_wait', {threadId, runId, timeoutMs: 1000}, wait)
      case 'settle':
      case 'unarchive':
      case 'archive':
        // Organization is confirmed by re-reading the target, not this response.
        return t.call('t3_thread_organize', {threadId, action: op}, struct({}))
      default:
        throw Error('unknown action')
    }
  })
  return run(work.pipe(supply(level,'Error'), scoped, provide(merge(node,crypto,net,fetch))))
}

threadCall(JSON.parse(readFileSync(0, 'utf8'))).then(value => {
  process.stdout.write(JSON.stringify(value))
}).catch(() => {
  // Never print task text, private file paths or raw server responses.
  process.exitCode = 1
})
