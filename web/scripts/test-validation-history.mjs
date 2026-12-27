import assert from 'node:assert/strict'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom', logLevel: 'error' })
const originalFetch = globalThis.fetch
try {
  const { loadHistory, parseRunId, reconcile, stored, runPath, waterRule } = await server.ssrLoadModule('/src/api/validationHistory.ts')
  const sample = { summary: { fallback_juice: 0.91, settlement_version: 'ah_v4_water_midpoint' },
    stored_summary_fields: ['fallback_juice', 'settlement_version'] }
  const rule = settle_book => waterRule({ ...sample, settle_book })
  assert.match(rule('pinnacle_then_macau'), /平博.*机构水位.*澳门固定 0.91/)
  assert.equal(rule('macau_close'), '澳门固定 0.91')
  assert.doesNotMatch(rule('crown_close'), /澳门/)
  sample.summary.settlement_version = 'ah_v4_macau_actual_or_095'
  assert.match(rule('macau_close'), /真实水位.*回落 0.91/)
  for (const text of ['0', '-1', '1.2', '3e3', '1abc', '', '9007199254740993']) assert.equal(parseRunId(text), null)
  assert.equal(runPath(parseRunId('0042')), '/validate?run_id=42')
  assert.equal(stored({ summary: { hits: 0 }, stored_summary_fields: [] }, 'hits'), undefined)
  assert.equal(stored({ summary: { hits: 0 }, stored_summary_fields: ['hits'] }, 'hits'), 0)
  const controller = new AbortController()
  const read = () => loadHistory(42, controller.signal)
  for (const total of [0, 501, 5001]) {
    const offsets = []
    globalThis.fetch = async (path, options) => {
      assert.equal(options?.method ?? 'GET', 'GET')
      assert.equal(options.signal, controller.signal)
      const url = new URL(path, 'http://localhost')
      if (url.pathname === '/api/strategies/runs/42') return Response.json({ id: 42 })
      assert.equal(url.pathname, '/api/strategies/runs/42/cache')
      const offset = Number(url.searchParams.get('offset'))
      const limit = Number(url.searchParams.get('limit'))
      offsets.push(offset)
      assert.equal(offset, (offsets.length - 1) * 500)
      assert.equal(limit, 500)
      const count = Math.min(total - offset, limit)
      return Response.json({ run_id: 42, offset, count, total,
        next_offset: offset + count === total ? null : offset + count,
        items: Array.from({ length: count }, (_, i) => ({
          run_id: 42, id: (offset + i + 1) * 3, pnl_units: -0.123456, metrics: { pnl_amount: 0.29 },
        })),
      })
    }
    const { entries } = await read()
    assert.equal(entries.length, total)
    assert.equal(offsets.length, Math.ceil(total / 500) || 1)
    const measures = reconcile(entries, { cache_rows: total, pnl_amount: total * 0.29, pnl_units: -total * 0.123456 })
    assert.equal(measures.rows.ok, true)
    assert.equal(measures.amount.ok, true)
    assert.equal(measures.units.ok, true)
    if (total) {
      assert.equal(entries.at(-1).id, total * 3)
      entries.at(-1).metrics.pnl_amount = 0.30
      const changed = reconcile(entries, { n: total - 1, pnl_amount: total * 0.29 })
      assert.equal(changed.amount.ok, false)
      assert.equal(changed.rows.ok, false)
      assert.equal(changed.units.ok, null)
    }
  }
  const old = reconcile([{ pnl_units: 1.25 }], { pnl_units: 1.25, pnl_amount: 0 })
  assert.equal(old.amount.ok, null)
  assert.equal(old.amount.missing, 1)
  assert.equal(old.units.ok, true)
  const one = { id: 3, run_id: 42 }
  for (const change of [{ next_offset: 0 }, { offset: 1 }, { run_id: 6 }, { count: 1 },
    { total: 3 }, { items: [one, one] }, { items: [one, { id: 4, run_id: 5 }] }]) {
    globalThis.fetch = async url => Response.json(url.endsWith('42') ? { id: 42 }
      : { run_id: 42, total: 2, count: 2, offset: 0, next_offset: null, items: [one, { ...one, id: 5 }], ...change })
    await assert.rejects(read(), /分页|行序/)
  }
  globalThis.fetch = async () => Response.json({ id: 41 })
  await assert.rejects(read(), /编号不符/)
  globalThis.fetch = async () => new Response(null, { status: 404 })
  await assert.rejects(read(), /未找到/)
  globalThis.fetch = async url => url.endsWith('42') ? Response.json({ id: 42 }) : new Response(null, { status: 503 })
  await assert.rejects(read(), /503/)
  globalThis.fetch = async () => { controller.abort(); return Response.json({ id: 42 }) }
  await assert.rejects(read(), { name: 'AbortError' })
  console.log('历史验证整页读取、两种精度、异常页与旧字段检查通过')
} finally {
  globalThis.fetch = originalFetch
  await server.close()
}
