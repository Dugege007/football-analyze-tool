import { checkAdaptive, type Adaptive } from './adaptive.ts'
import { checkRolling, type Rolling } from './rolling.ts'

/** Only local JSON documents are accepted. No API client, network access or persistence. */
export type Counts = Record<string, number>
type Mode = 'demo' | 'history' | 'live'
export type Day = {
  day: string, seal: string, slot: string, saved: string, program: string | null, freeze: string,
  trained: number, pressure: number, training: string, config: string, input: string,
  excluded: { key: string, reason: string }[]
}
export type Model = {
  p?: number[], outcome?: number[], margin?: number[], direction?: number | null,
  reason?: string, values?: number[], detail: Record<string, unknown>
}
export type Score = { nll: number | null, brier: number, rps: number, net: number, stress: number, state: number }
export type Match = {
  key: string, fixture: string, league: string, home: string, away: string, kickoff: string, cut: string,
  day: string, mode: Mode, status: string, seal: string, available: string | null, goals?: number[],
  missing: string[], skipped: string[], reasons: string[], paired: boolean, pin_problem: string | null,
  listing: { received: string, digest: string } | null,
  feedback?: { received: string, cleared: string, source: string, digest: string },
  quote: { received: string, source: string, digest: string, lines: Record<string, (number | null)[]>,
    odds: Record<string, (number | null)[]>, total?: (number | null)[], total_water?: string } | null,
  models: Record<string, Model>, scores: Record<string, Score>
}
export type Metrics = {
  n: number, selected: number, abstained: number, nll: number | null, brier: number | null,
  rps: number | null, net: number, stress: number, drawdown: number, stress_drawdown: number,
  infinite: number, per_choice: number | null
}
export type Pair = {
  n: number, model: Metrics, base: Metrics, only_base?: number, only_model?: number,
  difference: Pick<Metrics, 'net' | 'stress' | 'brier' | 'rps' | 'nll'>,
  decisions: Record<string, {n: number, model_net: number, base_net: number, model_stress: number, base_stress: number}>
}
export type Comparison = Pair & {
  anchor: string, months: Record<string, Pair>, buckets: Record<string, Pair>, lines: Record<string, Pair>,
  decomposition: {n: number, outright: number | null, conditional: number | null, total: number | null}
}
export type Coverage = {
  computed: number, reasons: Counts, outside: number, accepted: number, gated: number,
  metrics: Metrics, months: Record<string, Metrics>,
  calibration: { from: number, n: number, predicted: number, observed: number }[]
}
export type Report = {
  schema: 'forecast-lab/1', mode: Mode | null, as_of: string, days: Day[], rows: Match[],
  evaluation: {
    summary: { candidates: number, excluded: number, paired: number, exclusions: Counts,
      missing: Counts, problems: Counts, statuses: Counts, paired_statuses: Counts },
    models: Record<string, Coverage>, comparisons: Record<string, Comparison>,
    risk: { n: number, accepted: Record<string, Metrics>, matched: Record<string, Metrics> },
    replacements: { n: number, nll: number | null, infinite: number },
    uncertainty: { eligible: false, n: number, blocks: number, block_n: number, calendar: number,
      days_with_pairs: number, gaps: number, tail_days: number, repeats: number, complete_months: string[],
      day_interval: number[] | null, block_interval: number[] | null, leave_month_out: Record<string, number | null>,
      reason: string }
  }
}

export const MAX_SIZE = 64 * 1024 * 1024
const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const text = (v: unknown) => typeof v === 'string' && v.length > 0 && v.length <= 512
const labelList = (v: string[]) => Array.isArray(v) && v.every(text)
const sha = (v: string) => text(v) && /^[0-9a-f]{64}$/.test(v)
const date = (v: string) => text(v) && /^\d{4}-\d\d-\d\d$/.test(v) && new Date(v).toISOString().slice(0, 10) === v
const time = (v: string) => text(v) && /(?:Z|[+-]\d{2}:\d{2})$/.test(v) && num(Date.parse(v))
const maybe = (v: unknown) => v === null || num(v)
const object = (v: unknown) => v !== null && typeof v === 'object' && !Array.isArray(v)
const total = (v: number[]) => v.reduce((a, b) => a + b, 0)
const close = (a: number, b: number) => Math.abs(a - b) < 1e-8
const mass = (v: number[] | undefined, size: number) =>
  Array.isArray(v) && v.length === size && v.every(x => num(x) && x >= 0) && close(total(v), 1)
const triple = (v: (number | null)[]) => Array.isArray(v) && v.length === 3 && v.every(maybe)
const counts = (v: Counts) => object(v) && Object.values(v).every(count)

function check(condition: unknown) {
  if (!condition) throw new Error('报告字段或统计不一致')
}

function metrics(x: Metrics) {
  check([x.n, x.selected, x.abstained, x.infinite].every(count) && x.selected + x.abstained === x.n)
  check([x.net, x.stress, x.drawdown, x.stress_drawdown].every(num))
  check([x.nll, x.brier, x.rps, x.per_choice].every(maybe))
  check((x.nll === null) === (!x.n || x.infinite > 0) && (x.brier === null) === !x.n && (x.rps === null) === !x.n)
}

function pair(x: Pair) {
  metrics(x.model)
  metrics(x.base)
  check(x.n === x.base.n && x.n === x.model.n)
  const d = x.difference
  check([d.net, d.stress].every(num) && [d.nll, d.brier, d.rps].every(maybe))
  for (const k of ['net', 'stress', 'nll', 'brier', 'rps'] as const) {
    const a = x.model[k], b = x.base[k], y = d[k]
    check(a === null || b === null ? y === null : num(y) && close(a - b, y))
  }
  check(object(x.decisions) && total(Object.values(x.decisions).map(g => g.n)) === x.n)
  for (const g of Object.values(x.decisions)) {
    check(count(g.n) && [g.model_net, g.base_net, g.model_stress, g.base_stress].every(num))
  }
}

function match(r: Match, names: Set<string>) {
  check([r.key, r.home, r.away, r.fixture, r.league].every(text) && r.home !== r.away)
  check(time(r.kickoff) && time(r.cut) && (r.available === null || time(r.available)))
  check([r.missing, r.skipped, r.reasons].every(labelList) && typeof r.paired === 'boolean')
  check(r.pin_problem === null || text(r.pin_problem))
  check(['confirmed', 'refund', 'cancelled', 'pending', 'disputed'].includes(r.status))
  check(r.status === 'confirmed' ? r.goals?.length === 2 && r.goals.every(count) : r.goals === undefined)
  if (r.feedback !== undefined) {
    check(time(r.feedback.received) && time(r.feedback.cleared) && sha(r.feedback.digest) && text(r.feedback.source))
  }
  if (r.listing !== null) check(time(r.listing.received) && sha(r.listing.digest))
  if (r.quote !== null) {
    check(text(r.quote.source) && time(r.quote.received) && sha(r.quote.digest))
    check(object(r.quote.odds) && object(r.quote.lines))
    check([...Object.values(r.quote.odds), ...Object.values(r.quote.lines)].every(triple))
    check(r.quote.total === undefined || triple(r.quote.total))
    check(r.quote.total_water === undefined || text(r.quote.total_water))
  }
  check(object(r.models) && object(r.scores))
  const h = r.quote?.lines.pinnacle?.[0]
  for (const [k, m] of Object.entries(r.models)) {
    check(names.has(k) && object(m.detail))
    if (m.outcome !== undefined) check(mass(m.outcome, 3) && mass(m.margin, 21))
    if (m.p === undefined) {
      check(text(m.reason) && !(k in r.scores))
      continue
    }
    check(num(h) && Number.isInteger(h) && Math.abs(h) <= 36 && !r.pin_problem)
    check(mass(m.p, 5) && mass(m.margin, 21) && mass(m.outcome, 3))
    check(r.quote?.lines.pinnacle?.slice(1).every(x => num(x) && x >= .5 && x <= 1.5))
    check(m.values?.length === 2 && m.values?.every(num) && [-1, 0, 1].includes(m.direction!))
    const bins = [0, 0, 0, 0, 0]
    m.margin!.forEach((v, i) => { bins[Math.max(0, Math.min(4, (i - 10) * 4 - h! + 2))] += v })
    check(m.p.every((v, i) => close(v, bins[i])))
    check([total(m.margin!.slice(11)), m.margin![10], total(m.margin!.slice(0, 10))]
      .every((v, i) => close(v, m.outcome![i])))
    if (r.goals) {
      const s = r.scores[k]
      const y = Math.max(-2, Math.min(2, (r.goals[0] - r.goals[1]) * 4 - h!))
      const p = m.p[y + 2]
      check(s.state === y && [s.net, s.stress, s.brier, s.rps].every(num))
      check(p === 0 ? s.nll === null : num(s.nll) && close(-Math.log(p), s.nll))
    }
  }
  for (const k of Object.keys(r.scores)) check(r.goals && r.models[k]?.p)
}

export function parseLocal(json: string): Report | Adaptive | Rolling {
  const doc = parseFile(json)
  if (doc?.schema === 'forecast-rolling/1') return checkRolling(doc)
  return doc?.schema === 'forecast-adaptive/1' ? checkAdaptive(doc) : checkReport(doc)
}

export function parseReport(json: string): Report {
  const doc = parseFile(json)
  if (doc?.schema !== 'forecast-lab/1') throw new Error('请选择 forecast-lab/1 格式的报告')
  return checkReport(doc)
}

function parseFile(json: string): Report | Adaptive | Rolling {
  check(json.length <= MAX_SIZE)
  const doc = JSON.parse(json.replace(/^\uFEFF/, ''), (key, value) => {
    check(key !== '__proto__' && key !== 'constructor' && key !== 'prototype' &&
          (typeof value !== 'number' || num(value)))
    return value
  }) as Report | Adaptive | Rolling
  return doc
}

function checkReport(doc: Report): Report {
  if (doc?.schema !== 'forecast-lab/1') throw new Error('请选择 forecast-lab/1 格式的报告')
  check(time(doc.as_of) && Array.isArray(doc.days) && Array.isArray(doc.rows))
  check(doc.mode === null ? !doc.days.length : ['demo', 'history', 'live'].includes(doc.mode))
  const e = doc.evaluation, s = e.summary, u = e.uncertainty
  const keys = new Set<string>(), seals = new Map<string, string>()
  for (const d of doc.days) {
    check(date(d.day) && text(d.slot) && time(d.saved) && time(d.freeze) && num(d.pressure))
    check([d.seal, d.training, d.config, d.input].every(sha) && (d.program === null || sha(d.program)))
    check(!seals.has(d.seal) && count(d.trained) && Array.isArray(d.excluded))
    seals.set(d.seal, d.day)
    for (const item of d.excluded) {
      check(text(item.key) && text(item.reason) && !keys.has(item.key))
      keys.add(item.key)
    }
  }
  check(keys.size === s.excluded && object(e.models) && object(e.comparisons))
  const names = new Set(Object.keys(e.models))
  for (const k of names) check(/^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(k) && !(k in Object.prototype))
  for (const r of doc.rows) {
    check(r.mode === doc.mode && date(r.day) && seals.get(r.seal) === r.day && !keys.has(r.key))
    match(r, names)
    keys.add(r.key)
  }
  check(keys.size === s.candidates && doc.rows.filter(r => r.paired).length === s.paired)
  check([s.exclusions, s.missing, s.statuses, s.paired_statuses, s.problems].every(counts))
  check(total(Object.values(s.statuses)) === doc.rows.length && total(Object.values(s.paired_statuses)) === s.paired)
  for (const [name, m] of Object.entries(e.models)) {
    check(counts(m.reasons) && [m.computed, m.outside, m.accepted, m.gated].every(count))
    metrics(m.metrics)
    check(doc.rows.filter(r => r.models[name]?.p).length === m.computed)
    check(doc.rows.filter(r => r.scores[name]).length === m.metrics.n && m.accepted + m.gated === m.metrics.n)
    check(Array.isArray(m.calibration) && m.calibration.every(b =>
      count(b.n) && [b.from, b.predicted, b.observed].every(num)))
    Object.values(m.months).forEach(metrics)
  }
  for (const [name, c] of Object.entries(e.comparisons)) {
    check(names.has(name) && text(c.anchor) && !(c.anchor in Object.prototype))
    check(doc.rows.filter(r => r.scores[name] && r.scores[c.anchor]).length === c.n)
    check(count(c.only_base!) && count(c.only_model!))
    pair(c)
    for (const groups of [c.months, c.buckets, c.lines]) {
      check(object(groups) && total(Object.values(groups).map(g => g.n)) === c.n)
      Object.values(groups).forEach(pair)
    }
    const d = c.decomposition
    check(count(d.n) && [d.total, d.outright, d.conditional].every(maybe))
  }
  check(u.eligible === false && text(u.reason) && labelList(u.complete_months))
  check([u.n, u.blocks, u.block_n, u.calendar, u.gaps, u.tail_days, u.repeats, u.days_with_pairs].every(count))
  check([u.day_interval, u.block_interval].every(v => v === null || (Array.isArray(v) && v.length === 2 && v.every(num))))
  check(Object.values(u.leave_month_out).every(maybe) && count(e.risk.n))
  for (const set of [e.risk.accepted, e.risk.matched]) {
    metrics(set.selective)
    metrics(set.confidence)
  }
  check(count(e.replacements.n) && maybe(e.replacements.nll) && count(e.replacements.infinite))
  return doc
}
