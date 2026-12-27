import { useCallback, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, Button, Card, Empty, Input, Space, Spin, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useLatestRequest } from '../api/useLatestRequest'
import { loadHistory, parseRunId, reconcile, stored, waterRule, type SavedEntry } from '../api/validationHistory'
import {
  LEAK_SUSPECT_TAG, labelDirection, labelResultCode, labelRunStatus, labelScope,
  labelSettleBook, readLeakSuspect,
} from '../labels'
import { notEvaluableLines } from './compareSplit'
import { DecisionEvidence } from '../components/DecisionEvidence'
import './ValidatePage.css'

const books: Record<string, string> = { macau: '澳门', pinnacle: '平博', crown: '皇冠' }
const water: Record<string, string> = {
  actual: '真实', fallback: '回落', fixed_macau: '固定', tier_midpoint: '档位换算',
}
const absent = '未记录'
function digits(value: unknown, places: number) {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(places) : '—'
}

const columns: ColumnsType<SavedEntry> = [
  { title: '行号', dataIndex: 'id', width: 72 },
  { title: '比赛编号', width: 190, render: (_, r) => r.metrics?.match_uid || `场次 #${r.match_id}` },
  { title: '方向', width: 72, render: (_, r) => labelDirection(r.metrics?.direction ?? r.side) },
  { title: '盘口', width: 70, render: (_, r) => r.line ?? '—' },
  { title: '结算机构', width: 110, render: (_, r) =>
    r.settled_with ? (books[r.settled_with] ?? r.settled_with) + (r.fallback_book ? '（回退）' : '') : '—' },
  { title: '水位', width: 120, render: (_, r) => {
    const source = r.metrics?.juice_source
    return `${r.metrics?.juice_used ?? '—'} ${source ? water[source] ?? source : ''}`
  } },
  { title: '比分', width: 65, render: (_, r) => {
    const { home_goals: home, away_goals: away } = r.metrics ?? {}
    return home == null || away == null ? '—' : `${home}–${away}`
  } },
  { title: '结果', width: 82, render: (_, r) => r.result_code ? labelResultCode(r.result_code) : '—' },
  { title: '盈亏金额', width: 102, align: 'right', render: (_, r) => digits(r.metrics?.pnl_amount, 2) },
  { title: '盈亏份数', width: 112, align: 'right', render: (_, r) => digits(r.pnl_units, 6) },
  { title: '投入金额', width: 102, align: 'right', render: (_, r) => digits(r.metrics?.amount, 2) },
  { title: '投入份数', width: 94, align: 'right', render: (_, r) => r.stake_units ?? '—' },
  { title: '玩法', width: 64, render: (_, r) => r.market === 'ah' ? '亚盘' : r.market },
  { title: '原因', width: 190, render: (_, r) => r.metrics?.reasons?.join('、') || '—' },
]

type History = Awaited<ReturnType<typeof loadHistory>>

function Ledger({ entries, run }: History) {
  const [filter, setFilter] = useState('')
  const visible = useMemo(() => {
    const term = filter.trim()
    return term ? entries.filter(row => row.metrics?.match_uid?.includes(term)
      || String(row.match_id) === term || String(row.id) === term) : entries
  }, [entries, filter])
  const checks = useMemo(() => reconcile(entries, run.summary), [entries, run])
  return (
    <>
      <Card size="small" title="全量对账">
        <div className="validation-checks">
          {([['明细行数', checks.rows], ['盈亏金额', checks.amount], ['盈亏份数', checks.units]] as const)
            .map(([name, c]) => (
              <div key={name}>
                <span>{name}</span>
                {c.ok === null ? <Tag>无法核对</Tag> : c.ok
                  ? <Tag color="success">一致</Tag> : <Tag color="error">不一致</Tag>}
                <strong>{digits(c.actual, c.digits)}</strong>
                <Typography.Text type="secondary">
                  摘要 {digits(c.saved, c.digits)}{c.missing > 0 && ` · ${c.missing} 行缺值`}
                </Typography.Text>
              </div>
            ))}
        </div>
        {Object.values(checks).some(c => c.ok === false) &&
          <Alert showIcon type="error" title="摘要与明细不一致，请复核历史记录的完整性。" />}
        {Object.values(checks).some(c => c.ok === null) &&
          <Alert showIcon type="warning" title="部分原始数据缺失或超出可核对精度，未按零补齐。" />}
      </Card>
      <Card size="small" title={`逐场明细 · ${visible.length} / ${entries.length} 行`}>
        <Input allowClear aria-label="查找比赛" placeholder="查找比赛编号、场次 ID 或缓存行号"
          style={{ maxWidth: 340, marginBottom: 12 }} value={filter} onChange={e => setFilter(e.target.value)} />
        <Table size="small" rowKey="id" columns={columns} dataSource={visible} scroll={{ x: 1445 }}
          expandable={{ columnTitle: '时点', columnWidth: 60,
            expandedRowRender: row => <DecisionEvidence timing={row.metrics?.timing} /> }}
          pagination={{ defaultPageSize: 20, showSizeChanger: true, showQuickJumper: true }}
          locale={{ emptyText: entries.length ? '未找到符合条件的明细' : '本次验证未保存明细行' }} />
      </Card>
    </>
  )
}

function Summary({ run }: Pick<History, 'run'>) {
  const get = (key: string) => stored(run, key)
  const summary = run.summary
  const pinned = get('data_rev_source') === 'explicit' || !!String(run.params?.data_rev ?? '')
  const leak = readLeakSuspect(run, summary)
  const n = get('n_eligible') ?? get('n') ?? get('sample_count')
  const hits = get('hits') ?? get('signal_count')
  const coverage = typeof n === 'number' && n > 0 && typeof hits === 'number'
    ? `${(100 * hits / n).toFixed(1)}%` : '—'
  const reasons = get('n_not_evaluable_by_reason') ? notEvaluableLines(summary, true) : null
  return (
    <Card size="small" title={`单方案历史记录 #${run.id}`} extra={<Tag>{labelRunStatus(run.status)}</Tag>}>
      {leak.suspect && <Alert showIcon type="warning" title={LEAK_SUSPECT_TAG} description={leak.reason} />}
      {run.error_text && <Alert showIcon type="error" title={run.error_text} />}
      <dl className="validation-facts">
        <div><dt>方案版本</dt><dd>{run.strategy_key || `定义 #${run.strategy_def_id}`} @ {run.strategy_version ?? absent}
          {run.version_source === 'definition' && '（旧记录引用当前定义）'}</dd></div>
        <div><dt>范围与完成时间</dt><dd>{labelScope(run.scope)} · {run.finished_at ?? absent}</dd></div>
        <div><dt>结算机构</dt><dd>{labelSettleBook(run.settle_book)}</dd></div>
        <div><dt>水位口径</dt><dd>{waterRule(run)}</dd></div>
        <div><dt>触发 / 可评估 · 覆盖率</dt>
          <dd>{String(hits ?? '—')} / {String(n ?? '—')} · {coverage}</dd></div>
        <div><dt>不可评估</dt><dd>{String(get('n_not_evaluable') ?? absent)}
          {!!get('n_not_evaluable') && ` · ${reasons?.join('，') || '原因未记录'}`}</dd></div>
        <div className="validation-wide"><dt>数据版本</dt>
          <dd>{pinned && <Tag color="gold">手动固定</Tag>}{String(get('data_rev') ?? run.params?.data_rev ?? absent)}</dd></div>
      </dl>
      {pinned && <Alert showIcon type="info" title="手动版本仅用于复用缓存，不能还原当时的数据库。实时叠加会读取当前库。" />}
      <details>
        <summary>核查标签、指纹与跳过原因</summary>
        <div>标签 {run.run_label ?? absent} · 方案定义 #{run.strategy_def_id}</div>
        <div>验证指纹 {run.run_fingerprint ?? absent}</div>
        <div>版本来源 {String(get('data_rev_source') ?? absent)}</div>
        <div>结算版本 {String(get('settlement_version') ?? get('settlement') ?? absent)}</div>
        <div>跳过明细 {JSON.stringify(get('skipped_detail') ?? absent)}</div>
      </details>
    </Card>
  )
}

function RecordView({ id }: { id: number }) {
  const request = useCallback((signal: AbortSignal) => loadHistory(id, signal), [id])
  const { data, loading, error, retry } = useLatestRequest(request)
  if (loading) return <Spin />
  if (error || !data) return <Alert showIcon type="error" title={error || '读取记录失败'}
    action={<Button size="small" onClick={retry}>重试</Button>} />
  return <><Summary run={data.run} /><Ledger {...data} /></>
}

function Lookup({ initial }: { initial: string }) {
  const [, setSearch] = useSearchParams()
  const [input, setInput] = useState(initial)
  const id = parseRunId(input.trim())
  return (
    <form onSubmit={e => { e.preventDefault(); if (id) setSearch({ run_id: String(id) }) }}>
      <Space wrap>
        <Input aria-label="验证记录编号" placeholder="输入验证记录编号" inputMode="numeric"
          value={input} onChange={e => setInput(e.target.value)} allowClear />
        <Button type="primary" htmlType="submit" disabled={!id}>打开记录</Button>
        {input && !id && <Typography.Text type="danger">请输入有效的正整数编号</Typography.Text>}
      </Space>
    </form>
  )
}

export default function ValidatePage() {
  const [search] = useSearchParams()
  const raw = search.get('run_id') ?? ''
  const id = parseRunId(raw)
  return (
    <div className="validation-page">
      <div className="validation-heading">
        <div>
          <Typography.Title level={3} style={{ margin: 0 }}>历史验证</Typography.Title>
          <Typography.Text type="secondary">按编号读取已保存的单方案记录，无需重新验证。</Typography.Text>
        </div>
        <Lookup key={raw} initial={raw} />
      </div>
      {id ? <RecordView key={id} id={id} /> : <Card>
        <Empty description={raw ? '验证编号无效' : '从方案或对比页打开验证编号，也可以直接输入编号。'}>
          <Space><Link to="/schemes">前往方案工场</Link><Link to="/compare">查看方案对比</Link></Space>
        </Empty>
      </Card>}
    </div>
  )
}
