import { Tag } from 'antd'
import type { PredictionTiming } from '../api/types'

const origins: Record<string, string> = {
  api_opening: '接口初盘，开盘时间未知',
  live: '原始采集', backfill: '事后补写', historical_projection: '历史规则盘', unknown: '来源不明',
}
const points: Record<string, string> = { open: '初盘', mid: '中盘', close: '临盘' }
const issues: Record<string, string> = {
  historical_or_external: '历史口径或上游声明', explicit_reimport: '经过重导',
  unverified_version: '缺版本或配置指纹', rule_not_confirmed: '规则、权重或来源未核实',
  input_mismatch: '原始输入与当前预测不符', schedule_unproven: '赛程时点待核实',
  prediction_time_unproven: '产生或保存时间不满足前向要求', result_time_unproven: '赛果时间待核实',
  incomplete_quotes: '报价依据不完整', time_missing: '缺报价时间', quote_unusable: '报价不可用',
  quote_after_cutoff: '报价晚于决策', capture_outside_window: '取得时间不在有效窗口',
  not_original_capture: '缺原始采集证据', wrong_close_target: '临盘目标时刻不符',
  open_time_unknown: '初盘有截止前报价佐证，开盘时刻未记录',
  open_time_unknown_after_decision_possible: '初盘缺少截止前的同机构报价佐证',
}

export function DecisionEvidence({ timing }: { timing?: PredictionTiming | null }) {
  const proof = timing?.evidence
  if (!timing || !proof) return <span>未保存决策时点证据，仅作历史回放。</span>
  const clock = proof.clock
  const forward = timing.classification === 'forward'
  return (
    <div style={{ overflowWrap: 'anywhere', maxWidth: 920 }}>
      <Tag color={forward ? 'blue' : 'default'}>{forward ? '前向时点已核对' : '历史回放'}</Tag>
      {timing.strategy} · {proof.version || '未记录版本'}{proof.reimport && ' · 显式重导'}
      <div>竞彩日 {clock?.jingcai_date || '—'} · 已知开赛 {clock?.kickoff_at || '—'}
        {clock?.time_inferred && '（推定）'}</div>
      <div>决策截止 {clock?.decision_at || '未记录'} · 预测产生 {proof.prediction_at || '未记录'}</div>
      <div>本地保存 {timing.stored_at || '—'} · 赛果可用 {timing.result_available_at || '未记录'}</div>
      {proof.quotes?.length ? proof.quotes.map((q, i) => (
        <div key={i}>
          {String(q.book ?? '—')} {points[q.point] ?? String(q.point ?? '—')} · {origins[q.origin] ?? '上游声明'}
          {' '}· 报价 {String(q.recorded_at ?? '—')} · 取得 {String(q.fetched_at ?? '—')}
          {' '}· 盘口 {String(q.line ?? q.handicap ?? '—')} · 主客水位 {String(q.home_water ?? '—')} / {String(q.away_water ?? '—')}
          {q.witness && <div>同机构{points[q.witness.point]}佐证 · 取得 {q.witness.fetched_at}</div>}
        </div>
      )) : <div>未保存报价依据</div>}
      {proof.source === 'shadow_asof' && <div>预测输入采用接口符号，负值为主让。结算盘采用仓库符号，正值为主让。</div>}
      {!!timing.issues.length && <div>回放原因 · {timing.issues.map(code => issues[code] ?? code).join('、')}</div>}
      <div>配置指纹 {proof.config_fingerprint || '未记录'}</div>
    </div>
  )
}
