import { apiBase } from '../api/dataSource'
import type { Book, Row } from './types'

type Unit = 'cell' | 'target' | 'match'
type Source = { status: string; updated_at?: string }
export type Evidence = {
  match_uid: string
  evidence_at?: string | null
  target_key?: string | null
  target_at?: string | null
  kickoff_original?: string | null
  channel?: string
  point?: string
  book?: Book
  market?: 'asian' | 'euro_1x2'
  snapshot_id?: number
  referenced_snapshot_id?: number
  rule_id?: number
  differences?: string[]
  values?: { field: string; expected: number | null; current: number | null }[]
  excluded_reason?: string
}
export type Reason = { code: string; unit: Unit; items: Evidence[] }
export type Quality = {
  jingcai_date: string
  scope: 'jingcai'
  match_uids: string[]
  checked_at: string
  as_of: string
  sources: { targets: Source; daily_check: Source; odds: Source }
  metrics: {
    matches: number
    due_targets: number | null
    unavailable_targets: number | null
    no_odds_targets: number | null
    review_matches: number
    pending_results: number
    checked_cells: number | null
    unknown_cells: number | null
  }
  reasons: Reason[]
}

export const reasonInfo: Record<string, [string, string]> = {
  capture_error: ['采集异常', '检查当时的请求记录和后续补救回执'],
  capture_unresolved: ['采集未决', '比对目标时间、返回内容和最近回执'],
  ingest_failed: ['入库失败', '核对该目标的入库拒绝原因'],
  ingest_pending: ['入库待确认', '核对报价与入库回执的采集时间'],
  no_odds: ['已结案无盘', '查看该目标的无盘回执'],
  postpone_ts_unknown: ['改期公告时间待核', '核实改期公告的发布时间'],
  postpone_void_pending: ['改期有效性待核', '核对原定时间、新开赛时间和官方结论'],
  kickoff_jc_conflict: ['开赛时间冲突', '核对竞彩与赛程来源的开赛时间'],
  manual_review: ['人工复核', '查看该场的人工复核记录'],
  pending_result: ['待赛果', '核对完场比分和特殊状态记录'],
  excluded: ['排除的快照', '核实来源、主客方向及报价完整性'],
  missing_snapshot: ['缺快照', '核对该时点原始报价与入库回执'],
  missing_projection: ['缺规则盘', '比对快照和投影清单，核实投影开关'],
  source_withdrawn: ['源快照已撤', '按引用编号查看原快照和撤回记录'],
  source_mismatch: ['来源不一致', '比对引用编号、两个时刻和让球方向'],
  value_mismatch: ['盘口值不一致', '比对快照、规则盘与人工调整记录'],
  manual_kept: ['人工或附注保留', '核实人工录入或附注，保留原记录'],
  source_unknown: ['来源待核', '核对原始记录，保留现有值'],
}

export const units: Record<Unit, string> = { cell: '格', target: '个目标', match: '场' }

export function ticketMap(rows: Row[], day: string) {
  return new Map(rows.filter((r) => !r._mock && r.match.listing_role !== 'kickoff' && r.match.jingcai_date === day)
    .map((r) => [r.match_id, r]))
}

export async function loadDailyQuality(day: string, asOf: string | null, tickets: Map<string, Row>, signal: AbortSignal) {
  const query = new URLSearchParams({ date: day, scope: 'jingcai' })
  if (asOf) query.set('as_of', asOf)
  let res: Response
  try {
    res = await fetch(`${apiBase}/table/daily-quality?${query}`, { signal })
  } catch {
    throw new Error('日核对接口连接失败')
  }
  if (!res.ok) throw new Error(`日核对加载失败（HTTP ${res.status}）`)
  const data = await res.json() as Quality
  signal.throwIfAborted()
  if (data?.jingcai_date !== day || data.scope !== 'jingcai' || (asOf && Date.parse(data.as_of) !== Date.parse(asOf))) {
    throw new Error('日核对日期、范围或截止时间与数据表不符')
  }
  if (data.metrics?.matches !== tickets.size || !Array.isArray(data.match_uids) ||
      new Set(data.match_uids).size !== tickets.size || data.match_uids.some((id) => !tickets.has(id))) {
    throw new Error('原场清单已变化，请关闭日核对并刷新数据表')
  }
  const sources = data.sources
  if (!sources?.targets?.status || !sources.odds?.status || !sources.daily_check?.status ||
      !Array.isArray(data.reasons) || data.reasons.some((group) => !Array.isArray(group.items) ||
        group.items.some((item) => !tickets.has(item.match_uid)))) {
    throw new Error('日核对来源或明细不完整')
  }
  return data
}
