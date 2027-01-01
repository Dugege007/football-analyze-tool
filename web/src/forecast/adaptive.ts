/** Client-side checks for an offline replay. No external data or code loading. */
export type Space = 'three' | 'five'
export type Loss = { nll: number | null, brier: number }
type Dict<T> = Record<string, T>
type Vector = number[]
type Probabilities = Dict<Vector>
export type Source = {
  family: string, market: 'three' | 'partial' | 'integer' | 'asian', source: string,
  digest: string, received: string, published: string | null, line: number | null,
  odds: (number | null)[] | null, match: number, late: boolean,
}
type Observation = Source & {
  p: Vector, weight: number, agreement: number, depth: number, freshness: number, history: number,
  timeliness: number, trust: number, missing?: number, exponent?: number, price_history?: number,
}
type Proof = { source: string, digest: string, kind: string, received: string | null, released: string | null,
  ready: string | null, goals: number[] | null }
export type AdaptiveRow = {
  key: string, fixture: string, day: string, kickoff: string, cutoff: string, group: string,
  home: string | null, away: string | null, league: string | null, names: (string | null)[],
  display?: { home: string, away: string, league: string },
  route: string, anchor: string, confidence: string, spread: number, support: number[], total: number,
  evidence: { sources: Observation[], target: Source[], notes: string[], line: number | null,
    estimated: boolean, effective: number, quality: number, weighted: number[] | null, market: number[] | null },
  prior: Dict<number>, shares: Dict<number>, history: Dict<number>, skipped: string[],
  variants: Dict<Vector[]>, three: Probabilities, five: Probabilities,
  result: {kind: string, goals: number[] | null, versions: Proof[]},
  loss: Partial<Record<Space, Dict<Loss>>>,
}
export type AdaptiveDay = {
  day: string, verified: number, single: number,
  grid: {single: number, used: number, mass: number, effective: number, bias_mass: number}[],
  label_mix: Dict<{ history: number, shares: number[], mean: number }>
}
export type Adaptive = {
  schema: 'forecast-adaptive/1', mode: 'history' | 'demo', eligible: false,
  grace: number, source: string, manifest: {mode: string, program: string, grace: number},
  policy: { weights: number[], half_life: number, fresh_hours: number, learning_rate: number,
    global_prior: number, team_prior: number, shrink: number },
  rows: AdaptiveRow[], days: AdaptiveDay[],
  rejected: {source: string | null, reason: string, digest: string | null}[], omissions: {key: string, reason: string}[],
  evaluation: {overall: {n: number, scored: number, routes: Dict<number>, labels: Dict<number>, late: number,
    three: Dict<Metric>, five: Dict<Metric>}},
}
type Metric = {n: number, nll: number | null, brier: number | null, infinite: number, coverage: number}
export const methods = ['adaptive', 'market', 'weighted', 'bias', 'estimate', 'teams', 'poisson', 'global']
export const experts = ['teams', 'poisson', 'bias', 'global']
export const routes = ['multi', 'single', 'estimate', 'teams', 'global', 'cold']
export const grades = ['high', 'medium', 'low', 'none']
export const kinds = ['verified', 'single', 'review', 'withdrawn', 'pending', 'conflict']

function check(ok: unknown): asserts ok {
  if (!ok) throw new Error('自适应预测报告的结构、时点或数值不一致')
}
const positive = (n: number) => Number.isFinite(n) && n >= 0
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const unit = (n: number) => positive(n) && n <= 1 + 1e-10
const close = (x: number, y: number) => Math.abs(x-y) < 1e-8
const equal = (x: number | null, y: number | null) => x === null || y === null ? x === y : close(x, y)
const sum = (xs: number[]) => xs.reduce((a, b) => a+b, 0)
const vector = (xs: number[], n: number) => Array.isArray(xs) && xs.length === n && xs.every(unit) && close(sum(xs), 1)
const text = (s: string) => typeof s === 'string' && s.length > 0 && s.length <= 512
const sha = (s: string) => text(s) && /^[a-f0-9]{64}$/.test(s)
const time = (s: string) => text(s) && /(?:Z|[+-]\d\d:\d\d)$/.test(s) && Number.isFinite(Date.parse(s))
const day = (s: string) => text(s) && /^\d{4}-\d\d-\d\d$/.test(s) && new Date(s).toISOString().slice(0, 10) === s
const exactKeys = (o: object, expected: string[]) => !Array.isArray(o) && Object.keys(o).length === expected.length &&
  expected.every(k => Object.hasOwn(o, k))
const scores = (v: number[]) => Array.isArray(v) && v.length === 2 && v.every(x => count(x) && x <= 99)
const same = (a: Vector, b: Vector) => a.length === b.length && a.every((x,i) => close(x, b[i]))
export const late = (r: AdaptiveRow) => [...r.evidence.sources, ...r.evidence.target].some(q => q.late)

export function error(p: Vector, y: number): Loss {
  return { nll: p[y] === 0 ? null : -Math.log(p[y]),
    brier: sum(p.map((x, i) => (x - Number(i === y))**2)) }
}
export const average = (v: (number | null)[]) => !v.length || v.includes(null) ? null : sum(v as number[]) / v.length
export const outcome = (goals: number[]) => 1 - Math.sign(goals[0] - goals[1])
export function metric(values: Loss[]) {
  return {n: values.length, nll: average(values.map(x => x.nll)), brier: average(values.map(x => x.brier)),
    infinite: values.filter(x => x.nll === null).length}
}

function checkQuote(q: Source, r: AdaptiveRow, grace: number) {
  check(text(q.family) && text(q.source) && sha(q.digest) && time(q.received))
  const seen = Date.parse(q.received), cut = Date.parse(r.cutoff)
  check(q.published === null || (time(q.published) && Date.parse(q.published) <= seen))
  check((q.match === 1 || q.match === .5) && q.late === (seen >= cut))
  if (q.late) check(grace > 0 && seen <= cut + grace*60000 && seen <= Date.parse(r.kickoff) - 3000000)
  if (q.market === 'asian') check(q.line === r.evidence.line && q.odds === null)
  else {
    check(Array.isArray(q.odds) && q.odds.length === 3 && q.odds.every(v => v === null ||
      (Number.isFinite(v) && v > 1 && v <= 10000)))
    check(q.odds.filter(x => x === null).length === Number(q.market === 'partial'))
    check(q.market === 'integer' ? Number.isInteger(q.line) && Math.abs(q.line!) <= 5 : q.line === null)
  }
}

function validateRow(r: AdaptiveRow, d: AdaptiveDay, grace: number, weights: number[]) {
  check([r.key, r.fixture, r.group].every(text) && time(r.kickoff) && time(r.cutoff))
  check(Array.isArray(r.names) && r.names.length === 2 &&
    [r.home, r.away, r.league, ...r.names].every(x => x === null || text(x)))
  if (r.display !== undefined) check([r.display.home, r.display.away, r.display.league].every(text))
  const clock = Date.parse(r.day + 'T00:00:00+08:00')
  const ko = Date.parse(r.kickoff)
  check(ko > clock && ko < clock + 2*86400000 && Date.parse(r.cutoff) === Math.min(ko-3600000, clock+22*3600000))
  check(routes.includes(r.route) && grades.includes(r.confidence) && unit(r.spread) && positive(r.total))
  check(Array.isArray(r.support) && r.support.length === 2 && r.support.every(positive))
  const e = r.evidence
  check(Array.isArray(e.notes) && e.notes.every(text) && unit(e.quality) && positive(e.effective))
  check(Array.isArray(e.target) && Array.isArray(e.sources) && new Set(e.sources.map(q => q.family)).size === e.sources.length)
  check(e.line === null ? !e.target.length : Number.isInteger(e.line) && Math.abs(e.line) <= 36 && e.target.length)
  for (const q of e.target) {
    check(q.market === 'asian' && q.match === 1)
    checkQuote(q, r, grace)
  }
  for (const q of e.sources) {
    checkQuote(q, r, grace)
    check(['partial', 'integer', 'three'].includes(q.market) && vector(q.p, 3) &&
      [q.freshness, q.agreement, q.timeliness, q.depth].every(unit) && positive(q.trust) && positive(q.history))
    if (q.market === 'partial') check(q.missing === q.odds!.indexOf(null) && positive(q.exponent!) && positive(q.price_history!))
    check(e.estimated === (q.market !== 'three'))
  }
  if (e.sources.length) {
    check(vector(e.sources.map(x => x.weight), e.sources.length) && vector(e.weighted!, 3))
    check(e.weighted!.every((v, i) => close(v, sum(e.sources.map(q => q.weight*q.p[i])))))
    check(e.estimated ? e.market === null && r.route === 'estimate' && same(r.three.estimate, e.weighted!)
      : same(r.three.weighted, e.weighted!) && same(r.three.market, e.market!) &&
        r.route === (e.sources.length > 1 ? 'multi' : 'single') &&
        e.market!.every((v, i) => close(v, sum(e.sources.map(q => q.p[i]))/e.sources.length)))
  } else {
    check(!e.estimated && e.weighted === null && e.market === null && ['cold','teams','global'].includes(r.route))
  }
  check(Object.hasOwn(r.three, 'market') === Boolean(e.market) && Object.hasOwn(r.three, 'estimate') === e.estimated)
  const names = Object.keys(r.shares)
  check(names.length && names.every(k => methods.includes(k) && k !== 'adaptive' && Object.hasOwn(r.three, k)))
  check(exactKeys(r.history, names) && exactKeys(r.prior, names) && Object.values(r.history).every(positive))
  check(vector(Object.values(r.shares), names.length) && vector(Object.values(r.prior), names.length))
  check(r.three.adaptive.every((v,i) => close(v, sum(names.map(k => r.three[k][i]*r.shares[k])))))
  check(Array.isArray(r.skipped) && r.skipped.every(k => Object.hasOwn(r.three, k)))
  check(exactKeys(r.variants, experts.filter(k => Object.hasOwn(r.three,k))))
  for (const [k, vs] of Object.entries(r.variants)) {
    check(Array.isArray(vs) && vs.length === weights.length && vs.every(p => vector(p, 3)))
    check(r.three[k].every((v,i) => close(v, sum(vs.map((p,j) => p[i]*d.label_mix[k].shares[j])))))
  }
  const {kind, goals, versions} = r.result
  check(kinds.includes(kind) && Array.isArray(versions))
  check(['verified','single','review'].includes(kind) ? scores(goals!) : goals === null)
  check(versions.every(x => text(x.source) && sha(x.digest) && kinds.includes(x.kind) &&
    ((x.kind === 'review' && x.received === null && x.released === null && x.ready === null) ||
    (time(x.received!) && time(x.released!) && Date.parse(x.received!) <= Date.parse(x.released!) &&
      (x.kind === 'review' ? x.ready === null : time(x.ready!) && Date.parse(x.ready!) >= Date.parse(x.released!)))) &&
    (x.kind === 'withdrawn' ? x.goals === null : scores(x.goals!))))
  if (goals) check(versions.some(x => x.kind === kind && x.goals && same(x.goals, goals)))
  const fiveNames = e.line === null || r.route === 'cold' ? [] : Object.keys(r.three).filter(k => !r.skipped.includes(k))
  check(exactKeys(r.five, fiveNames))
  check(exactKeys(r.loss, goals ? (fiveNames.length ? ['three','five'] : ['three']) : []))
  for (const space of ['three','five'] as const) {
    const values = r[space]
    if (goals && Object.keys(values).length) check(exactKeys(r.loss[space]!, Object.keys(values)))
    for (const [name, p] of Object.entries(values)) {
      check(methods.includes(name) && vector(p, space === 'three' ? 3 : 5))
      if (goals) {
        const y = space === 'three' ? outcome(goals) : 2 + Math.min(2, Math.max(-2,(goals[0]-goals[1])*4-e.line!))
        const expected = error(p, y), given = r.loss[space]![name]
        check(equal(given.nll, expected.nll) && close(given.brier, expected.brier))
      }
    }
  }
}

export function checkAdaptive(doc: Adaptive): Adaptive {
  check(doc.schema === 'forecast-adaptive/1' && ['demo','history'].includes(doc.mode) && doc.eligible === false)
  check(sha(doc.source) && sha(doc.manifest.program) && doc.manifest.mode === doc.mode &&
    count(doc.grace) && doc.grace <= 10 && doc.manifest.grace === doc.grace)
  const {weights, half_life, fresh_hours, global_prior, team_prior, shrink, learning_rate} = doc.policy
  check(Array.isArray(weights) && weights.length >= 2 && weights.length <= 11 && weights[0] === 0 &&
    weights.at(-1) === 1 && weights.every((v, i) => unit(v) && (!i || v > weights[i-1])))
  check([half_life, fresh_hours, global_prior, team_prior, shrink].every(v => positive(v) && v > 0)
      && positive(learning_rate))
  check(Array.isArray(doc.days) && doc.days.length && Array.isArray(doc.rows) && doc.rows.length)
  const days = new Map<string, AdaptiveDay>()
  for (const d of doc.days) {
    check(day(d.day) && !days.has(d.day) && count(d.verified) && count(d.single))
    days.set(d.day, d)
    check(Array.isArray(d.grid) && d.grid.length === weights.length && d.grid.every((x, i) =>
      x.single === weights[i] && count(x.used) && x.used <= d.verified+d.single &&
      [x.mass, x.effective, x.bias_mass].every(positive) && x.mass <= x.used+1e-8 && x.effective <= x.used+1e-8))
    check(exactKeys(d.label_mix, experts))
    for (const m of Object.values(d.label_mix)) {
      check(positive(m.history) && vector(m.shares, weights.length) && unit(m.mean))
      check(close(m.mean, sum(m.shares.map((s, i) => s * weights[i]))))
    }
  }
  const keys = new Set<string>(), fixtures = new Set<string>(), all = doc.evaluation.overall
  let previous = ''
  for (const r of doc.rows) {
    check(!keys.has(r.key) && !fixtures.has(r.fixture) && days.has(r.day) && r.day >= previous)
    keys.add(r.key)
    fixtures.add(r.fixture)
    previous = r.day
    validateRow(r, days.get(r.day)!, doc.grace, weights)
  }
  check([...new Set(doc.rows.map(x => x.day))].join() === [...days.keys()].join())
  check(Array.isArray(doc.rejected) && doc.rejected.every(x => text(x.reason) &&
    ((x.source === null && x.digest === null) || (text(x.source!) && sha(x.digest!)))))
  check(Array.isArray(doc.omissions) && doc.omissions.every(x => text(x.key) && text(x.reason)))
  check(all.n === doc.rows.length && all.scored === doc.rows.filter(x => x.result.goals).length &&
    all.late === doc.rows.filter(late).length)
  for (const k of routes) check((all.routes[k] ?? 0) === doc.rows.filter(r => r.route === k).length)
  for (const k of kinds) check((all.labels[k] ?? 0) === doc.rows.filter(r => r.result.kind === k).length)
  for (const space of ['three','five'] as const) {
    const models = methods.filter(k => doc.rows.some(r => r[space][k]))
    check(exactKeys(all[space], models))
    for (const k of models) {
      const scores = doc.rows.flatMap(r => r.loss[space]?.[k] ?? [])
      const actual = metric(scores), v = all[space][k]
      check(v.coverage === doc.rows.filter(r => r[space][k]).length && v.n === actual.n &&
        actual.infinite === v.infinite && equal(actual.nll, v.nll) && equal(actual.brier,v.brier))
    }
  }
  return doc
}
