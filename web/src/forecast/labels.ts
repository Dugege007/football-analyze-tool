import type { Match, Model } from './report'

export const names: Record<string, string> = {
  market: '五家基线', calibrated: '五家校准', residual: '竞彩单场修正', margin: '净胜幅度', tilt: '单场幅度校正',
  timing: '距开球时长', six: '六家均值', rating: '常规实力分', odds_rating: '赔率实力分',
  points_rank: '积分分位', points: '场均积分', cover: '净胜球减让幅', style: '对手关系',
  lineup: '首发变化', total: '大小球约束', xg: '预期进球偏差', N5: 'N5 多家', 'N5-PIN': 'N5 平博',
  uniform: '模型等权', blend: '历史加权组合', selective: '分歧筛选', confidence: '置信度筛选',
  swap_pinnacle: '竞彩替换平博', swap_macau: '竞彩替换澳门', swap_crown: '竞彩替换皇冠',
  swap_bet365: '竞彩替换 Bet365', swap_william: '竞彩替换威廉',
}
export const modelInfo: Record<string, string> = {
  market: '五家机构胜平负分别去水后等权平均，再反解主客进球分布。',
  calibrated: '用此前核准的赛果校准五家概率中的强弱、主场和平局偏差。',
  residual: '扣除竞彩与五家之间惯常的强弱和时点差异，只用本场额外偏移修正五家校准值。',
  timing: '在五家校准基础上，考察从截止到开球的剩余时间。',
  tilt: '只调整赢一球与赢更多的相对概率。保留各场强弱差异、胜平负和赢两球及以上的内部分布。',
  margin: '保留五家胜平负，调整赢一球、两球和更多的比例。让半球及以下的五态不变。',
  six: '五家和竞彩各自去水，六家等权。结算盘仍来自平博。',
  rating: '用实际结果与双方实力分推算的预期之差，逐场更新双方分数。',
  odds_rating: '用实际结果与当时赔率推算的预期之差，逐场更新双方分数。',
  points_rank: '按过往每场胜平负计算积分分布，再比较两队实际积分所在的分位。',
  points: '比较双方近几场可见比赛的平均积分。',
  cover: '比较近期实际净胜球超出当时让幅的程度。',
  style: '直接交手和共同对手的表现，先扣除市场预期，再对稀少记录收缩。',
  lineup: '比较截止前官宣首发和更早预估的主客强度差。',
  total: '用同批实际大小球双边报价约束总进球，保留胜平负概率。',
  xg: '比较两队过去比赛中预期净胜球与实际净胜球的偏差。',
  N5: '从联赛比分拟合低比分修正模型，按多家独立盘口的中位偏差确定方向。',
  'N5-PIN': '使用相同的进球模型，仅以平博盘口判断方向。',
  uniform: '各成员概率等权平均，作为历史加权的对照。',
  blend: '按此前已封存且有核准结果的共同场次确定非负权重。',
  selective: '成员分歧偏高时主动跳过。五态概率和加权组合完全一致。',
  confidence: '平均分布的最高状态概率偏低时主动跳过。仍计入全部概率评分。',
}
export const providers: Record<string, string> = {
  pinnacle: '平博', crown: '皇冠', bet365: 'Bet365', william: '威廉', macau: '澳门', jc: '竞彩',
}
export const moves: Record<string, string> = {
  same: '共同同向', added: '仅本模型', removed: '仅对照', opposite: '方向相反', neither: '双方跳过',
}
export const states = ['全输', '半输', '走盘', '半赢', '全赢']
const terms: Record<string, string> = {
  confirmed: '已核准', pending: '待核', disputed: '证据不足或有争议', refund: '退款', cancelled: '取消',
  no_batch: '无报价', batch_conflict: '同刻报价冲突', quote_clock: '报价时间矛盾', quote_identity: '报价身份不符',
  stale_quote: '报价超出时限', late_quote: '报价晚到', blocked_quote: '停盘或回补', missing_odds: '缺少五家报价',
  lineup_unavailable: '阵容时点或身份未通过', no_lineup: '无首发资料', no_opponents: '没有交锋或共同对手',
  no_total: '无同批大小球', invalid_total: '大小球水位不可用', incompatible_total: '大小球与胜平负不相容',
  missing_xg: '窗口内缺少 xG', member_unavailable: '成员未齐', blend_failed: '组合未收敛',
  no_decisive_results: '尚无分出胜负的记录', insufficient_history: '有效历史不足', insufficient_team_history: '球队记录不足', fit_failed: '拟合未收敛',
  no_target: '无可用结算盘', inversion_failed: '进球分布反解失败', invalid_extra: '竞彩报价异常',
  no_tick: '无对应报价', water_missing: '无实际水位', water_invalid: '水位异常', line_invalid: '盘口无效',
  missing_listing: '无赛前收录凭据', late_listing: '收录晚到', listing_identity: '收录信息不符',
  no_eligible_batch: '无合规批次', schedule_review: '赛程待核', late_seal: '错过封存', before_freeze: '未到训练时点',
  rho_incomplete: '联赛间检验证据不足', fit_not_converged: '未收敛', league_n_lt_min: '联赛场数不足',
  team_n_lt_min: '球队场数不足', league_wn_lt_min: '联赛有效权重不足', team_wn_lt_min: '球队有效权重不足',
  real_water_lt_3: '真实双边水位不足三家', books_lt_min: '有效机构不足', stale_tick: '报价已过期',
  identity_quarantine: '身份需隔离复核', missing_identity: '身份缺失', no_identity: '身份缺失',
  no_live_batch: '无合规实收批次', no_pinnacle_line: '缺平博盘口', unresolved_schedule: '赛程待定',
  history: '历史回放', demo: '合成演示', live: '本机赛前记录', non_league: '非联赛或范围待核',
  friendly: '友谊赛', cup: '杯赛', international: '国际赛',
  shallow: '0 至 0.5 球', medium: '0.75 至 1.25 球', deep: '1.5 球及以上',
  incomplete_calendar: '日历有缺口或当天尚未结束', few_blocks: '完整有效四周块不足六个',
  infinite_loss: '实际状态被分配零概率', review_required: '仍需核对预登记与独立性', empty: '暂无记录',
}
export const explain = (s: string) => Object.hasOwn(terms, s) ? terms[s] : Object.hasOwn(providers, s) ? providers[s] : s
export const label = (s: string) => Object.hasOwn(names, s) ? names[s] : s
export const ordered = (keys: string[]) => [
  ...Object.keys(names).filter(k => keys.includes(k)), ...keys.filter(k => !Object.hasOwn(names, k)),
]
export const fmt = (v: number | null | undefined, n = 3, sign = false) => {
  if (v == null) return '—'
  const rounded = v.toFixed(n)
  return Number(rounded) === 0 ? (0).toFixed(n) : (sign && v > 0 ? '+' : '') + rounded
}
export const diff = (v: number | null, n = 5) => fmt(v, n, true)
export const pct = (v: number | undefined, n = 1) => v === undefined ? '—' : fmt(100 * v, n) + '%'
export const tone = (v: number | null) => v == null || Math.abs(v) < 1e-10 ? '' : v < 0 ? 'better' : 'worse'
export const at = (v?: string | null) => !v ? '—' : new Date(Date.parse(v) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ')
export const side = (m: Model) => !m.p ? explain(m.reason ?? '') : m.detail.accepted === false
  ? '主动跳过' : m.direction === 1 ? '主队' : m.direction === -1 ? '客队' : '无优势'
export const lineText = (r: Match) => {
  const h = r.quote?.lines.pinnacle?.[0]
  return h == null || r.pin_problem ? '无有效盘口' : h === 0 ? '平手' : (h > 0 ? '主让 ' : '客让 ') + Math.abs(h) / 4
}
export const team = (s: string) => /^\d+$/.test(s) ? '球队 ' + s : s
export const shortKey = (s: string) => s.replace(/^\d{4}-\d{2}-\d{2}\|/, '')
