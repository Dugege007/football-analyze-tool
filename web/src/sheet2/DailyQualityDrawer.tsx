import { useCallback, useMemo, useState } from 'react'
import { Alert, Button, Drawer, Empty, Pagination, Select, Space, Spin, Tag, Tooltip } from 'antd'
import { AuditOutlined, AimOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { useLatestRequest } from '../api/useLatestRequest'
import { HelpTip } from '../components/HelpTip'
import { renderBookResult } from './columns'
import { loadDailyQuality, reasonInfo, ticketMap, units, type Evidence, type Quality, type Reason } from './dailyQuality'
import { BOOK_NAME, type Row } from './types'
import './dailyQuality.css'

const pointName: Record<string, string> = {
  open: '初盘', rule_1110: '初盘', mid: '中盘', close: '临盘', t8: '赛前 8 小时', t1: '赛前 1 小时',
  d1500: '15 时待定', d2200: '22 时待定',
}
const fields: Record<string, string> = {
  snapshot_id: '快照编号', snapshot_recorded_at: '记录时间', snapshot_target_at: '目标时间',
  snapshot_source: '快照来源', sign_convention: '让球方向', from_channel: '来源通道', from_point: '来源阶段',
  handicap: '盘口', home_water: '主队水位', away_water: '客队水位', water_src: '水位来源',
  water_censored: '水位截断', home_win: '主胜', draw_win: '平局', away_win: '客胜', src: '来源',
  orientation_unverified: '方向未核实', line_null: '缺盘口', price_null: '缺赔率',
  placeholder_uid: '占位场次', placeholder_raw_path_or_fixture: '占位快照',
}
const sourceText: Record<string, string> = {
  missing: '缺回执', invalid: '回执无效', partial: '回执不全', stale: '到点后未更新',
  newer: '回执晚于截止', calculated: '本次读取', unavailable: '不可用',
}
const pageSize = 6

function time(value?: string | null, full = false) {
  if (!value || !Number.isFinite(Date.parse(value))) return '未知'
  const iso = new Date(Date.parse(value) + 8 * 3600 * 1000).toISOString()
  return iso.slice(full ? 0 : 5, 16).replace('T', ' ')
}

function Origin({ data }: { data: Quality }) {
  const { targets, odds, daily_check: daily } = data.sources
  const stage = targets.status === 'reported' ? time(targets.updated_at, true) : sourceText[targets.status] ?? '未知'
  return (
    <div className="dq-meta">
      <div>检查 {time(data.checked_at, true)}　截止 {time(data.as_of, true)}　北京时间</div>
      <Space wrap size={16}>
        <span className={targets.status === 'reported' ? '' : 'dq-warn'}>目标回执 · {stage}</span>
        <span>日核对 · {sourceText[daily.status] ?? '未知'}</span>
        <span>盘口审计 · {odds.status === 'calculated' ? `${data.metrics.checked_cells} 格` : '未知'}</span>
        {!!data.metrics.unknown_cells && <span className="dq-warn">时点未知 {data.metrics.unknown_cells} 格</span>}
      </Space>
    </div>
  )
}

function EvidenceRow({ item, code, row, locate }: { item: Evidence; code: string; row: Row; locate: (r: Row) => void }) {
  const { match } = row
  const [title, action] = reasonInfo[code] ?? ['待核对', '核对原始记录']
  const book = item.book
  const market = item.market === 'asian' ? 'ah' : 'x1x2'
  const place = [
    book && BOOK_NAME[book], item.market && (market === 'ah' ? '亚盘' : '欧赔'),
    item.channel && (item.channel === 'actual' ? '真实通道' : item.channel === 'rule' ? '规则通道' : '待定通道'),
    item.point && pointName[item.point],
  ].filter(Boolean).join(' · ')
  const detail = [...(item.differences ?? []), item.excluded_reason]
    .filter((field) => !item.values?.some((v) => v.field === field)).map((field) => field && fields[field]).filter(Boolean)
  return (
    <li className="dq-evidence">
      <div className="dq-row">
        <Space wrap size={8}>
          <Tag>{title}</Tag>
          <strong>{match.jc_id ?? row.match_id}　{match.home_team_canonical ?? match.home_team} — {match.away_team_canonical ?? match.away_team}</strong>
          <span className="dq-muted">{match.league_canonical ?? match.league}</span>
        </Space>
        <Button type="link" onClick={() => locate(row)} icon={<AimOutlined />}>定位</Button>
      </div>
      {place && <div>{place}{detail.length > 0 && <span className="dq-warn">　{detail.join('、')}</span>}</div>}
      {item.values?.map((v) => (
        <div key={v.field}>{fields[v.field]}　按快照 {v.expected ?? '空'}　规则盘 <strong className="dq-warn">{v.current ?? '空'}</strong></div>
      ))}
      <div className="dq-muted">
        {item.target_at && <>目标 {time(item.target_at)}　</>}
        {item.kickoff_original && <>原定 {time(item.kickoff_original)}　</>}
        {item.channel ? '证据' : '开赛'} {time(item.evidence_at)}
        {item.snapshot_id && <>　快照 #{item.snapshot_id}</>}
        {item.referenced_snapshot_id && item.referenced_snapshot_id !== item.snapshot_id && <>　引用 #{item.referenced_snapshot_id}</>}
        {item.rule_id && <>　规则盘 #{item.rule_id}</>}
      </div>
      {book && item.market && (
        <div className="dq-result">
          {BOOK_NAME[book]}赛果 {renderBookResult(row, book, market)}
          <span>多家平均 {renderBookResult(row, 'avg', market)}</span>
        </div>
      )}
      <div className="dq-action">{action}</div>
      <div className="dq-key">{item.target_key ?? row.match_id}</div>
    </li>
  )
}

type Filter = { code: string; page: number }
const defaultFilter: Filter = { code: '', page: 1 }
const member = (r: Reason, code: string) => {
  if (code === 'review') return r.unit === 'match' && r.code !== 'pending_result'
  if (code === 'unavailable') return r.code === 'capture_error' || r.code === 'capture_unresolved'
  return !code || r.code === code
}

type DayProps = {
  day: string
  rows: Row[]
  asOf: string | null
  filter: Filter
  change: (next: Filter) => void
  locate: (row: Row) => void
}

function Day({ day, rows, asOf, filter, change, locate }: DayProps) {
  const tickets = useMemo(() => ticketMap(rows, day), [rows, day])
  const request = useCallback((signal: AbortSignal) => loadDailyQuality(day, asOf, tickets, signal), [day, asOf, tickets])
  const { data, error, retry } = useLatestRequest(request)
  if (error) return <Alert type="error" showIcon title={error} action={<Button onClick={retry}>重试</Button>} />
  if (!data) return <Spin description="正在核对" size="large"><div style={{ height: 200 }} /></Spin>

  const m = data.metrics
  const summary: [string, string, number | null, string, string][] = [
    ['', '原场数', m.matches, '场', '当日竞彩'],
    ['unavailable', '到点未取得', m.unavailable_targets, '个', `到点目标 ${m.due_targets ?? '未知'}`],
    ['review', '待核对', m.review_matches, '场', `原场 ${m.matches}`],
    ['pending_result', '待赛果', m.pending_results, '场', `原场 ${m.matches}`],
    ['no_odds', '已结案无盘', m.no_odds_targets, '个', `到点目标 ${m.due_targets ?? '未知'}`],
  ]
  const select = (code: string) => change({ code: code === filter.code ? '' : code, page: 1 })
  const groups = data.reasons.filter((r) => member(r, filter.code))
  const entries = groups.flatMap((r) => r.items.map((item) => ({ code: r.code, item })))
  const page = Math.min(filter.page, Math.ceil(entries.length / pageSize) || 1)
  const incomplete = m.due_targets === null || m.checked_cells === null || !!m.unknown_cells
  return (
    <>
      <div className="dq-summary">
        {summary.map(([code, label, value, unit, denominator]) => (
          <button type="button" key={label} aria-pressed={!!code && filter.code === code}
            disabled={!!code && !value} onClick={() => select(code)}>
            {label}
            <span><strong>{value ?? '未知'}</strong>{value !== null && unit}</span>
            <small>{denominator}</small>
          </button>
        ))}
      </div>
      <Origin data={data} />
      <div className="dq-row">
        <Space size={4}><strong>核对明细</strong><HelpTip tip="原因可重叠。场次按原场去重，目标按编号计，盘口按机构、市场、通道和阶段逐格计。" /></Space>
        {filter.code && <Button type="link" onClick={() => change(defaultFilter)}>全部原因</Button>}
      </div>
      <Space size={[6, 6]} wrap>
        {data.reasons.map((r) => (
          <Button key={r.code} size="small" type={filter.code && member(r, filter.code) ? 'primary' : 'default'}
            onClick={() => select(r.code)}>{reasonInfo[r.code]?.[0] ?? '待核对'} {r.items.length} {units[r.unit]}</Button>
        ))}
      </Space>
      <ol className="dq-list">
        {entries.slice((page - 1) * pageSize, page * pageSize).map(({ code, item }, i) => (
          <EvidenceRow key={`${code}-${i}`} code={code} item={item} row={tickets.get(item.match_uid)!} locate={locate} />
        ))}
      </ol>
      {entries.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
        description={!m.matches ? '当日无竞彩原场' : incomplete ? '已读取的记录暂无核对项，部分来源未知' : '暂无核对项'} />}
      {entries.length > pageSize && <Pagination size="small" current={page} pageSize={pageSize} total={entries.length}
        showSizeChanger={false} onChange={(page) => change({ ...filter, page })} />}
    </>
  )
}

type Props = Pick<DayProps, 'rows' | 'asOf' | 'locate'> & { from: string; to: string; disabled: boolean }

export function DailyQuality({ from, to, rows, asOf, disabled, locate }: Props) {
  const [open, setOpen] = useState(false)
  const days = useMemo(() => {
    const ret = []
    for (let d = dayjs(from); d.format('YYYY-MM-DD') <= to; d = d.add(1, 'day')) {
      const value = d.format('YYYY-MM-DD')
      ret.push({ value, label: value })
    }
    return ret.reverse()
  }, [from, to])
  const [selected, setSelected] = useState<string>()
  const defaultDay = useMemo(() => {
    const originals = new Set(rows.filter((r) => !r._mock && r.match.listing_role !== 'kickoff').map((r) => r.match.jingcai_date))
    return days.find((d) => originals.has(d.value))?.value ?? to
  }, [days, rows, to])
  const day = selected ?? defaultDay
  const [filter, change] = useState(defaultFilter)
  return (
    <>
      <Tooltip title={disabled ? '加载接口场次后可核对' : '只读核对竞彩原场'}>
        <Button disabled={disabled} icon={<AuditOutlined />} onClick={() => setOpen(true)}>日核对</Button>
      </Tooltip>
      <Drawer open={open && !disabled} title={<Space>日核对<Tag color="blue">竞彩原场</Tag></Space>}
        size="min(820px, 100vw)" onClose={() => setOpen(false)} destroyOnHidden
        extra={<Select aria-label="核对竞彩日" style={{ width: 148 }} options={days} value={day}
          onChange={(d) => { setSelected(d); change(defaultFilter) }} />}>
        {open && !disabled && <Day day={day} rows={rows} asOf={asOf} filter={filter} change={change}
          locate={(r) => { locate(r); setOpen(false) }} />}
      </Drawer>
    </>
  )
}
