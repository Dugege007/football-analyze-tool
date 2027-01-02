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

const rolling = readFileSync(new URL('../src/forecast/rolling-demo.json', import.meta.url), 'utf8')
const panel = parseLocal(rolling)
assert.equal(panel.overall.n, 6)
assert.equal(panel.overall.scored, 5)
assert.equal(panel.overall.candidates.alternate.scored, 4)
assert.equal(panel.rows[0].history.home_mass, 0)
assert(panel.rows[1].history.overall_mass > 0)
assert.equal(panel.rows.at(-1).scores, undefined)
assert.throws(() => parseReport(rolling))
const plain = JSON.parse(rolling)
delete plain.history_policy
for (const r of plain.rows) delete r.history
assert.equal(parseLocal(JSON.stringify(plain)).schema, 'forecast-rolling/1')

const earlyPanel = structuredClone(plain)
earlyPanel.learning_clock = 'issued-day'
earlyPanel.rows[0].produced = '2024-02-29T23:59:59.999999+08:00'
assert.equal(parseLocal(JSON.stringify(earlyPanel)).learning_clock, 'issued-day')
for (const mutate of [
  d => { delete d.learning_clock },
  d => { d.learning_clock = 'unknown' },
  d => { d.learning_clock = null },
  d => {
    d.rows.at(-1).produced = '2024-03-05T16:00:00+08:00'
    d.rows.at(-1).kickoff = '2024-03-06T00:00:00+08:00'
  },
  d => { d.rows[0].produced = d.rows[0].kickoff },
  d => { d.rows[0].produced = '2024-02-29T20:00:00Z' },
  d => {
    d.at = '2024-03-06T22:00:00+08:00'
    d.rows.at(-1).produced = d.at
    d.rows.at(-1).kickoff = '2024-03-07T03:00:00+08:00'
  },
]) {
  const bad = structuredClone(earlyPanel)
  mutate(bad)
  assert.throws(() => parseLocal(JSON.stringify(bad)), 'accepted bad issue-day metadata: ' + String(mutate))
}
const wrongMode = JSON.parse(rolling)
wrongMode.learning_clock = 'issued-day'
assert.throws(() => parseLocal(JSON.stringify(wrongMode)), 'team rating clocks must stay tied to the business day')
for (const mutate of [
  d => { d.eligible = true },
  d => { d.at = '2024-03-06T11:59:59+08:00' },
  d => { d.policy.reference = 'absent' },
  d => { d.policy.rate = -1 },
  d => { d.history_policy.noise = 0 },
  d => { d.rows[1].display = {home: {}, away: 'A', league: 'B'} },
  d => { d.rows[0].history.away_mass = 1 },
  d => {
    const [first, , again] = d.rows
    for (const k of ['day', 'produced', 'kickoff']) again[k] = first[k]
    for (const k of ['received', 'cleared', 'ready']) again.feedback[k] = first.feedback[k]
    d.rows[1].day = first.day
    d.rows[1].produced = first.produced
  },
  d => { d.rows[0].history.price = 'invisible' },
  d => { d.rows[1].key = d.rows[0].key },
  d => { d.rows[0].kickoff = '2024-03-01T13:00:00+08:00' },
  d => { d.rows[1].feedback.ready = '2024-03-02T22:59:59.999999+08:00' },
  d => { d.rows.at(-1).scores = d.rows[0].scores },
  d => { d.rows[1].model_scores.team.nll += .01 },
  d => { d.rows[0].models.team = [.5,.3,.2] },
  d => { d.rows[1].prediction.league.p.reverse() },
  d => { d.rows[0].prediction.fixed.shares.team = 0 },
  d => { d.rows[0].prediction.support.alternate.overall = -1 },
  d => { d.overall.metrics.league.delta_nll = 42 },
  d => { d.overall.candidates.alternate.reference_nll = d.overall.metrics.reference.nll },
  d => { d.months['2024-03'].scored -= 1 },
  d => { delete d.leagues.B },
]) {
  const bad = JSON.parse(rolling)
  mutate(bad)
  assert.throws(() => parseLocal(JSON.stringify(bad)), 'accepted invalid rolling document: ' + String(mutate))
}
console.log('rolling forecast checks passed')

const statDemo = readFileSync(new URL('../src/forecast/stats-demo.json', import.meta.url), 'utf8')
const stats = parseLocal(statDemo)
assert.equal(stats.observations.visible, 4)
assert.equal(stats.rows[0].statistics.shifts.partial, 0)
assert.equal(stats.rows[1].statistics.shifts.paired, 0)
assert(stats.rows[1].statistics.shifts.partial < 0)
assert(stats.rows[2].statistics.parts.shots.home[0] > 0)
for (const mutate of [
  d => { delete d.stat_policy },
  d => { delete d.rows[1].statistics },
  d => { d.stat_policy.max_shift = 0 },
  d => { d.stat_policy.metrics.on_target.prior[0] = 52 },
  d => { d.observations.missing++ },
  d => { d.observations.invalid_cells = 300 },
  d => { d.stat_policy.single_weight = 0 },
  d => { d.rows[1].statistics.shifts.partial = 0 },
  d => { d.rows[2].statistics.parts.shots.partial += 5 },
  d => { d.rows[1].statistics.parts.shots.home = [-1, 0] },
  d => { d.rows[1].statistics.away = null },
  d => { d.rows[1].statistics.parts.shots.away[1] = 0 },
  d => { d.rows[0].statistics.parts.corners = {} },
  d => { d.rows.at(-1).statistics = d.rows[0].statistics },
]) {
  const bad = JSON.parse(statDemo)
  mutate(bad)
  assert.throws(() => parseLocal(JSON.stringify(bad)), 'accepted invalid statistics: ' + String(mutate))
}
console.log('partial statistics checks passed')
