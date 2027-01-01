import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parseLocal, parseReport } from '../src/forecast/report.ts'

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
assert.deepEqual(parseLocal(raw), example)
console.log('forecast-lab local report checks passed')

const sample = readFileSync(new URL('../src/forecast/adaptive-demo.json', import.meta.url), 'utf8')
const doc = parseLocal(sample)
assert.equal(doc.schema, 'forecast-adaptive/1')
assert.equal(doc.mode, 'demo')
assert.equal(doc.rows.length, 12)
assert.equal(doc.evaluation.overall.scored, 11)
assert.equal(doc.evaluation.overall.routes.estimate, 2)
assert.throws(() => parseReport(sample))
for (const mutate of [
  d => { d.schema = 'forecast-adaptive/2' },
  d => { d.eligible = true },
  d => { d.mode = 'live' },
  d => { d.mode = 'history' },
  d => { d.grace = 5 },
  d => { d.policy.weights.reverse() },
  d => { d.days[1].day = d.days[0].day },
  d => { d.days[2].label_mix.global.mean = -1 },
  d => { d.days[2].label_mix.teams.shares[0] = .95 },
  d => { d.days[4].grid[0].mass = 100 },
  d => { d.rows[0].fixture = d.rows[1].fixture },
  d => { d.rows[0].result.goals = [0,3] },
  d => { d.rows[1].evidence.sources[0].received = d.rows[1].cutoff },
  d => { d.rows[1].evidence.target[0].line = 3 },
  d => { d.rows[1].evidence.sources[0].weight = .9 },
  d => { d.rows[1].evidence.sources[1].family = d.rows[1].evidence.sources[0].family },
  d => { d.rows[1].three.global[0] = -1 },
  d => { d.rows[1].three.adaptive.reverse() },
  d => { d.rows[1].variants.global[0].reverse() },
  d => { d.rows[1].shares.weighted = 0 },
  d => { d.rows[1].loss.five.market.nll = 20 },
  d => { d.rows[1].loss.three.bias.brier = 5 },
  d => { d.rows[2].result.versions[0].released = 'bad' },
  d => { d.rows[5].evidence.estimated = false },
  d => { d.rows[5].five = d.rows[1].five },
  d => { d.evaluation.overall.scored = 7 },
  d => { d.evaluation.overall.three.adaptive.coverage-- },
  d => { d.evaluation.overall.routes.multi = 22 },
  d => { d.evaluation.overall.five.market.brier = 4 },
]) {
  const bad = JSON.parse(sample)
  mutate(bad)
  assert.throws(() => parseLocal(JSON.stringify(bad)), 'accepted invalid adaptive document: ' + String(mutate))
}
console.log('adaptive replay checks passed')
