import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parseReport } from '../src/forecast/report.ts'

const raw = readFileSync(new URL('../src/forecast/demo.json', import.meta.url), 'utf8')
const example = parseReport(raw)
assert.equal(example.mode, 'demo')
assert.equal(example.days.length, 2)
assert.equal(example.rows.length, 4)
assert.equal(example.evaluation.models.market.computed, 2)
assert.equal(example.rows[1].models.market.reason, 'no_target')
assert.equal(example.rows[3].status, 'pending')
assert.throws(() => parseReport('{}'))
assert.throws(() => parseReport(raw.replace('"schema":', '"__proto__":{}, "schema":')))
assert.throws(() => parseReport(raw.replace('"mode":"demo"', '"mode":"history"')))

const mutations = [
  d => { d.schema = 'future-version' },
  d => { d.rows[0].key = d.rows[2].key },
  d => { d.days[1].day = '2024-02-30' },
  d => { d.days[1].excluded.push({ key: d.rows[0].key, reason: 'test' }) },
  d => { d.rows[0].seal = d.days[1].seal },
  d => { d.rows[0].models.market.p.reverse() },
  d => { d.rows[0].models.market.margin[5] = -1 },
  d => { d.rows[0].models.market.outcome.reverse() },
  d => { d.rows[0].quote.lines.pinnacle[0] += 2 },
  d => { d.rows[0].quote.lines.pinnacle[1] = null },
  d => { d.rows[0].scores.market.nll = null },
  d => { d.rows[0].scores.market.state = 0 },
  d => { d.rows[1].goals = [2, 0] },
  d => { d.evaluation.summary.paired = 4 },
  d => { d.evaluation.models.market.computed = 4 },
  d => { d.evaluation.models.market.metrics.n = 7 },
  d => { d.evaluation.uncertainty.eligible = true },
  d => { d.evaluation.comparisons.market = {} },
]
for (const mutate of mutations) {
  const doc = JSON.parse(raw)
  mutate(doc)
  assert.throws(() => parseReport(JSON.stringify(doc)), 'unexpected acceptance ' + String(mutate))
}
console.log('forecast-lab local report checks passed')
