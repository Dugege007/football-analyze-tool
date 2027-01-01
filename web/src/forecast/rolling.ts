/** Reader for the local probability panel. Recompute paired metrics before displaying them. */
export const mixes = ['fixed', 'overall', 'league'] as const
type Mix = (typeof mixes)[number]
type Score = { nll: number, brier: number }
type History = {
  home: string | null, away: string | null, home_mass: number, away_mass: number,
  league_mass: number, overall_mass: number, price: 'accepted' | 'disabled' | 'late' | 'absent', strength: number
}
export type RollingRow = {
  key: string, league: string, day: string, kickoff: string, produced: string,
  models: Record<string, number[]>, history?: History,
  display?: {home: string, away: string, league: string},
  prediction: Record<Mix, {p: number[], shares: Record<string, number>}> & {
    support: Record<string, {overall: number, league: number}>
  },
  feedback?: {actual: number, received: string, cleared: string, ready: string, strength: number},
  scores?: Record<'reference' | Mix, Score>, model_scores?: Record<string, Score>
}
type Candidate = { n: number, scored: number } & Partial<Score & {
  reference_nll: number, reference_brier: number, delta_nll: number, delta_brier: number
}>
type Summary = {
  n: number, scored: number, candidates: Record<string, Candidate>,
  metrics: Partial<Record<'reference' | Mix, Score & {delta_nll: number}>>
}
export type Rolling = {
  schema: 'forecast-rolling/1', eligible: false, at: string, rows: RollingRow[],
  policy: {reference: string, priors: Record<string, number>, half_life: number, shrink: number, rate: number},
  history_policy?: {prior: number[], memory_days: number, rating_days: number, variance_days: number,
    noise: number, variance: number, clip: number, global_shrink: number, league_shrink: number},
  months: Record<string, Summary>, leagues: Record<string, Summary>, overall: Summary
}

function check(ok: unknown): asserts ok {
  if (!ok) throw new Error('滚动报告的概率、时点或配对统计不一致')
}
const valid = (x: number, lo = 0, hi = Infinity) => Number.isFinite(x) && x >= lo && x <= hi
const close = (x: number, y: number) => Number.isFinite(x) && Math.abs(x - y) < 1e-8
const id = (x: string) => typeof x === 'string' && x.length > 0 && x.trim() === x && [...x].length <= 180
const total = (xs: number[]) => xs.reduce((a, b) => a + b, 0)
const vector = (xs: number[]) => Array.isArray(xs) && xs.length === 3 &&
  xs.every(x => valid(x, Number.MIN_VALUE, 1)) && close(total(xs), 1)
const keys = (o: object, names: string[]) => o && typeof o === 'object' && !Array.isArray(o) &&
  Object.keys(o).length === names.length && names.every(k => Object.hasOwn(o, k))
const date = (s: string) => /^\d{4}-\d\d-\d\d$/.test(s) && new Date(s).toISOString().slice(0, 10) === s

function instant(s: string) {
  // The writer normalizes to Beijing time. Retain the last three microsecond digits at cutoffs.
  const parts = /^(\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:\.(\d{6}))?\+08:00$/.exec(s)
  check(parts && date(s.slice(0, 10)))
  return BigInt(Date.parse(parts[1] + '+08:00')) * 1000n + BigInt(parts[2] ?? '0')
}

function score(p: number[], actual: number, v: Score) {
  check(close(v.nll, -Math.log(p[actual])) && close(v.brier,
    total(p.map((x, i) => (x - Number(i === actual)) ** 2))))
}

function validateRow(r: RollingRow, policy: Rolling['policy'], limit: bigint, history: boolean) {
  const hour = 3600000000n
  check(id(r.key) && id(r.league) && date(r.day))
  const start = instant(r.day + 'T00:00:00+08:00')
  const produced = instant(r.produced), kickoff = instant(r.kickoff)
  check(start <= produced && produced <= limit && produced < start + 22n * hour &&
    produced < kickoff - hour && kickoff < start + 48n * hour)
  const ref = policy.reference
  const names = Object.keys(r.models)
  check(Object.hasOwn(r.models, ref) && !Array.isArray(r.models))
  check(keys(r.prediction.support, names.filter(k => k !== ref)))
  for (const k of names) {
    check(Object.hasOwn(policy.priors, k) && vector(r.models[k]))
    if (k !== ref) {
      const support = r.prediction.support[k]
      check(valid(support.overall) && valid(support.league, 0, support.overall + 1e-8))
    }
  }
  for (const mix of mixes) {
    const { p, shares } = r.prediction[mix]
    check(vector(p) && keys(shares, names) && Object.values(shares).every(x => valid(x, 0, 1)) &&
      close(total(Object.values(shares)), 1))
    check(p.every((x, i) => close(x, total(names.map(k => r.models[k][i] * shares[k])))))
  }
  if (r.display !== undefined) {
    check(keys(r.display, ['home', 'away', 'league']) && Object.values(r.display).every(id))
  }
  check(history === (r.history !== undefined))
  if (r.history) {
    const h = r.history
    check(vector(r.models.team) && vector(r.models.context))
    check((h.home === null || id(h.home)) && (h.away === null || id(h.away)) && (!h.home || h.home !== h.away))
    check(valid(h.overall_mass) && [h.home_mass, h.away_mass, h.league_mass].every(x => valid(x, 0, h.overall_mass + 1e-8)))
    check((h.home || h.home_mass === 0) && (h.away || h.away_mass === 0))
    check(['accepted', 'disabled', 'late', 'absent'].includes(h.price) &&
      (h.price === 'accepted' ? valid(h.strength, Number.MIN_VALUE, 1) : h.strength === 0))
  }
  if (!r.feedback) {
    check(r.feedback === undefined && r.scores === undefined && r.model_scores === undefined)
    return
  }
  const f = r.feedback, received = instant(f.received), cleared = instant(f.cleared), ready = instant(f.ready)
  check([0, 1, 2].includes(f.actual) && valid(f.strength, 0, 1) && received > kickoff && cleared >= received)
  check(ready === (cleared > kickoff + 4n * hour ? cleared : kickoff + 4n * hour) && ready <= limit)
  check(r.model_scores && r.scores && keys(r.model_scores, names) && keys(r.scores, ['reference', ...mixes]))
  score(r.models[ref], f.actual, r.scores.reference)
  for (const k of names) score(r.models[k], f.actual, r.model_scores[k])
  for (const k of mixes) score(r.prediction[k].p, f.actual, r.scores[k])
}

/** The same denominators are used for imported summaries and intersecting UI filters. */
export function summarize(rows: RollingRow[]): Summary {
  const scored = rows.filter(r => r.scores)
  const metrics: Summary['metrics'] = {}
  for (const k of ['reference', ...mixes] as const) {
    if (!scored.length) break
    const nll = total(scored.map(r => r.scores![k].nll)) / scored.length
    const brier = total(scored.map(r => r.scores![k].brier)) / scored.length
    metrics[k] = { nll, brier, delta_nll: nll - (metrics.reference?.nll ?? nll) }
  }
  const byModel = new Map<string, RollingRow[]>()
  for (const r of rows) for (const k of Object.keys(r.models)) {
    if (!byModel.has(k)) byModel.set(k, [])
    byModel.get(k)!.push(r)
  }
  const candidates = Object.fromEntries([...byModel].map(([k, present]) => {
    const eligible = present.filter(r => r.scores)
    const n = eligible.length
    const stats: Candidate = {n: present.length, scored: n}
    if (n) {
      stats.nll = total(eligible.map(r => r.model_scores![k].nll)) / n
      stats.brier = total(eligible.map(r => r.model_scores![k].brier)) / n
      stats.reference_nll = total(eligible.map(r => r.scores!.reference.nll)) / n
      stats.reference_brier = total(eligible.map(r => r.scores!.reference.brier)) / n
      stats.delta_nll = stats.nll - stats.reference_nll
      stats.delta_brier = stats.brier - stats.reference_brier
    }
    return [k, stats]
  }))
  return {n: rows.length, scored: scored.length, candidates, metrics}
}

function compare(actual: unknown, expected: unknown) {
  if (typeof expected === 'number') {
    check(typeof actual === 'number' && close(actual, expected))
  } else {
    check(actual && expected && typeof actual === 'object' && typeof expected === 'object')
    check(keys(actual, Object.keys(expected)))
    for (const [k, v] of Object.entries(expected)) compare((actual as Record<string, unknown>)[k], v)
  }
}

export function checkRolling(doc: Rolling): Rolling {
  check(doc.eligible === false && doc.schema === 'forecast-rolling/1' &&
    Array.isArray(doc.rows) && doc.rows.length > 0 && doc.rows.length <= 100000)
  const at = instant(doc.at)
  const p = doc.policy, names = Object.keys(p.priors)
  check(names.length >= 2 && names.length <= 64 && names.every(id) && !Array.isArray(p.priors) &&
    id(p.reference) && Object.hasOwn(p.priors, p.reference) && names.every(k => valid(p.priors[k], 1e-9, 1e9)))
  check(valid(p.half_life, .1, 36500) && valid(p.rate, 0, 10000) && valid(p.shrink, .01, 1e7))
  if (doc.history_policy !== undefined) {
    const cfg = doc.history_policy
    check(vector(cfg.prior) && valid(cfg.clip, .01, 20))
    check([cfg.memory_days, cfg.rating_days, cfg.variance_days].every(x => valid(x, .1, 36500)))
    check([cfg.variance, cfg.noise, cfg.global_shrink, cfg.league_shrink].every(x => valid(x, 1e-6, 1e6)))
  }
  let day = ''
  const seen = new Set<string>()
  for (const row of doc.rows) {
    validateRow(row, p, at, !!doc.history_policy)
    check(row.day >= day && !seen.has(row.key))
    day = row.day
    seen.add(row.key)
  }
  compare(doc.overall, summarize(doc.rows))
  for (const group of ['months','leagues'] as const) {
    const grouped = new Map<string, RollingRow[]>()
    for (const r of doc.rows) {
      const name = group === 'months' ? r.day.slice(0, 7) : r.league
      if (!grouped.has(name)) grouped.set(name, [])
      grouped.get(name)!.push(r)
    }
    check(keys(doc[group], [...grouped.keys()]))
    for (const [name, rows] of grouped) compare(doc[group][name], summarize(rows))
  }
  return doc
}
