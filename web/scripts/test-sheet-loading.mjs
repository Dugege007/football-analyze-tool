import assert from 'node:assert/strict'
import { createServer } from 'vite'

const originalFetch = globalThis.fetch
const day = '2026-11-07'
const asOf = '2026-11-10T00:00:00+08:00'
function item(n, echo = false) {
  const id = '六' + String(n).padStart(3, '0')
  return {
    match_id: day + '|' + id, row_id: day + '|' + id + (echo ? '#kickoff' : ''),
    match: { jc_id: id, jingcai_date: day, listing_role: echo ? 'kickoff' : 'ticket',
      list_date: echo ? '2026-11-09' : day, list_seq: n * 1000 },
  }
}

async function checkSheet({ loadRows }) {
  const load = (mode = 'api') => loadRows(mode, day, '2026-11-09', 'none')
  for (const legacy of [false, true]) {
    const offsets = []
    globalThis.fetch = async (url) => {
      const query = new URL(url, 'http://localhost').searchParams
      const offset = Number(query.get('offset'))
      offsets.push(offset)
      assert(offsets.length <= 2)
      if (offset) assert.equal(query.get('as_of'), asOf)
      const last = item(201)
      if (legacy) last.match.list_seq = 1000
      const items = offset ? (legacy ? [last, item(2, true)] : [last])
        : [...Array.from({ length: 200 }, (_, i) => item(i + 1)), item(2, true)]
      return Response.json({ total: 201, count: items.length, items, as_of: asOf, limit: 200,
        books: [offset ? 'macau' : 'pinnacle'], next_offset: legacy ? undefined : offset ? null : 200 })
    }
    const result = await load()
    assert.deepEqual(offsets, [0, 200])
    assert.equal(result.rows.length, 202)
    assert.equal(result.rows[1].row_id, item(2).row_id)
    assert.equal(result.rows.at(-2).row_id, item(201).row_id)
    assert.equal(result.rows.at(-1).row_id, item(2, true).row_id)
    assert.deepEqual(result.books, ['pinnacle'])
  }
  globalThis.fetch = async () => Response.json({ total: 0, next_offset: null, items: [item(2, true)] })
  assert.equal((await load()).rows.length, 1)
  const both = await load('both')
  assert(both.rows.some((r) => r._mock))
  assert.equal(both.rows.filter((r) => !r._mock).length, 1)
  assert.equal((await load('mock')).books, null)
  globalThis.fetch = async () => Response.json({ total: 2, next_offset: 0, items: [item(1)] })
  await assert.rejects(load(), /分页/)
  globalThis.fetch = async () => Response.json({ date_from: '2026-11-06', items: [] })
  await assert.rejects(load(), /日期/)
}

for (const fallback of ['0', '1']) {
  process.env.VITE_USE_MOCK = fallback
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom', logLevel: 'error' })
  try {
    const { listMatches } = await server.ssrLoadModule('/src/api/client.ts')
    const list = () => listMatches('2026-10-06', 'jingcai')
    globalThis.fetch = async () => Response.json({ date: day, scope: 'jingcai', items: [] })
    await assert.rejects(list(), /日期/)
    globalThis.fetch = async () => Response.json({ date: '2026-10-06', scope: 'jingcai', items: [] })
    assert.equal((await list()).source, 'api')
    globalThis.fetch = async () => new Response(null, { status: 503 })
    if (fallback === '0') await assert.rejects(list(), /加载失败/)
    else {
      const result = await list()
      assert.equal(result.source, 'mock')
      assert(result.data.items.length > 0)
    }
    if (fallback === '0') await checkSheet(await server.ssrLoadModule('/src/sheet2/load.ts'))
  } finally {
    globalThis.fetch = originalFetch
    await server.close()
  }
}
console.log('数据表分页、回显顺序、来源与赛程回退检查通过')
