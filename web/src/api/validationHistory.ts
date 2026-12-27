import { getValidationRun, type SummaryMetrics, type ValidationRunDetail as SavedRun } from './client'
import { apiBase } from './dataSource'
import type { PredictionTiming } from './types'

export interface SavedEntry {
  id: number
  run_id: number
  match_id: number
  market: string
  side?: string | null
  line?: number | null
  stake_units?: number | null
  result_code?: string | null
  pnl_units?: number | null
  settled_with?: string | null
  fallback_book?: string | null
  metrics?: {
    timing?: PredictionTiming
    match_uid?: string
    jingcai_date?: string
    direction?: string
    home_goals?: number
    away_goals?: number
    amount?: number
    juice_used?: number
    juice_source?: string
    pnl_amount?: number
    reasons?: string[]
  } | null
}

export function runPath(id: number): string {
  return `/validate?run_id=${id}`
}

export function parseRunId(text: string): number | null {
  const id = Number(text)
  return /^\d+$/.test(text) && Number.isSafeInteger(id) && id > 0 ? id : null
}

interface LedgerPage {
  run_id: number
  items: SavedEntry[]
  offset: number
  count: number
  total: number
  next_offset: number | null
}

/** 只读既有记录。分页中断时不交付任何部分合计，也不模拟或重算。 */
export async function loadHistory(id: number, signal: AbortSignal) {
  const url = `${apiBase}/strategies/runs/${id}`
  const run = await getValidationRun(id, apiBase, signal)
  signal.throwIfAborted()
  const entries: SavedEntry[] = []
  const size = 500
  let total: number | undefined
  let last = 0
  do {
    const offset = entries.length
    const response = await fetch(`${url}/cache?limit=${size}&offset=${offset}`, { signal })
    if (!response.ok) throw new Error(`读取验证明细失败（HTTP ${response.status}）。`)
    const page = await response.json() as LedgerPage
    signal.throwIfAborted()
    total ??= page.total
    if (page.run_id !== id || !Array.isArray(page.items) || page.offset !== offset
      || !Number.isSafeInteger(total) || total < 0 || total !== page.total
      || page.count !== page.items.length || page.count !== Math.min(size, total - offset)
      || page.next_offset !== (offset + page.count < total ? offset + page.count : null)) {
      throw new Error('验证明细分页不完整或接口版本过旧，请检查后重试。')
    }
    for (const row of page.items) {
      if (row.run_id !== id || !Number.isSafeInteger(row.id) || row.id <= last) {
        throw new Error('验证明细的编号或行序不符。')
      }
      last = row.id
      entries.push(row)
    }
  } while (entries.length < total)
  return { run, entries }
}

export function stored(run: SavedRun, key: string) {
  return run.stored_summary_fields?.includes(key) ? run.summary?.[key] : undefined
}

export function waterRule(run: SavedRun): string {
  const version = stored(run, 'settlement_version') ?? stored(run, 'settlement')
  if (!version) return '未记录'
  const fallback = stored(run, 'fallback_juice') ?? stored(run, 'juice')
  const value = typeof fallback === 'number' ? ` ${fallback}` : '（数值未记录）'
  const other = `按机构水位，缺失回落${value}`
  const macau = version === 'ah_v4_water_midpoint' ? `澳门固定${value}`
    : version === 'ah_v4_macau_actual_or_095' ? `澳门真实水位，缺失回落${value}` : null
  if (!macau || !run.settle_book) return String(version)
  if (run.settle_book.startsWith('macau_')) return macau
  if (run.settle_book === 'pinnacle_then_macau' || run.settle_book.includes('>')) {
    return `平博${other} · ${macau}`
  }
  return other
}

/** 金额按分加，份数按百万分之一份加。缺项和不一致分开报告。 */
export function reconcile(entries: SavedEntry[], summary: SummaryMetrics | null | undefined) {
  function check(values: (number | null | undefined)[], expected: unknown, digits: number) {
    const scale = 10 ** digits
    let sum = 0
    let missing = 0
    for (const value of values) {
      if (typeof value !== 'number' || !Number.isFinite(value)) missing++
      else sum += Math.round(value * scale)
    }
    const actual = missing || !Number.isSafeInteger(sum) ? null : sum / scale
    const saved = typeof expected === 'number' && Number.isFinite(expected) ? expected : null
    const ok = saved == null || actual == null ? null : sum === Math.round(saved * scale)
    return { actual, saved, ok, missing, digits }
  }
  return {
    rows: check(entries.map(() => 1), summary?.cache_rows ?? summary?.n, 0),
    amount: check(entries.map(row => row.metrics?.pnl_amount), summary?.pnl_amount, 2),
    units: check(entries.map(row => row.pnl_units), summary?.pnl_units, 6),
  }
}
