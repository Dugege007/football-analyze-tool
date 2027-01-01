import { useState } from 'react'
import type { Comparison, Coverage, Pair, Report } from './report'
import { diff, explain, fmt, label, modelInfo, moves, ordered, pct, tone } from './labels'
import Trend from './Trend'

type Props = { doc: Report, name: string, pick: (k: string) => void, open: (day: string) => void }

export function ModelChooser({ options, name, pick }: {options: string[], name: string, pick: (s: string) => void}) {
  return <select className="fl-model-picker" aria-label="预测模型" value={name} onChange={e => pick(e.target.value)}>
    {ordered(options).map(k => <option key={k} value={k}>{label(k)}</option>)}
  </select>
}

function Slices({ comparison }: { comparison: Comparison }) {
  const [group, setGroup] = useState<'months' | 'buckets' | 'lines'>('months')
  const rows = Object.entries(comparison[group])
  if (group === 'buckets') rows.sort((a, b) => ['shallow', 'medium', 'deep'].indexOf(a[0]) - ['shallow', 'medium', 'deep'].indexOf(b[0]))
  if (group === 'lines') rows.sort((a, b) => Number(a[0]) - Number(b[0]))
  return <section className="fl-panel">
    <div className="fl-line">
      <h3>分组对照</h3>
      <div className="fl-seg">
        <button aria-pressed={group === 'months'} onClick={() => setGroup('months')}>月份</button>
        <button aria-pressed={group === 'buckets'} onClick={() => setGroup('buckets')}>让幅</button>
        <button aria-pressed={group === 'lines'} onClick={() => setGroup('lines')}>逐盘</button>
      </div>
    </div>
    <div className="fl-scroll"><table>
      <thead><tr><th>分组</th><th>同场</th><th>损失差</th><th>净份差</th></tr></thead>
      <tbody>{rows.map(([key, p]) => <tr key={key}>
        <th>{group === 'lines' ? (Number(key) / 4) + ' 球' : explain(key)}</th>
        <td>{p.n}</td><td className={tone(p.difference.nll)}>{diff(p.difference.nll)}</td>
        <td>{p.n ? diff(p.difference.net, 2) : '—'}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="fl-note">差值均为本模型减去{label(comparison.anchor)}。五态对数损失越小越好，净份只作模拟对照。</p>
    <div className="fl-rule">
      <b>胜率与幅度</b><span>让 0.75 至 1.25 球 · {comparison.decomposition.n} 场</span>
    </div>
    <p>让方胜率损失差 <b>{diff(comparison.decomposition.outright)}</b>，条件幅度损失差 <b>{diff(comparison.decomposition.conditional)}</b>。</p>
  </section>
}

function Decisions({ pair }: { pair: Pair }) {
  return <div className="fl-scroll"><table>
    <thead><tr><th>选择变化</th><th>场数</th><th>本模型</th><th>对照</th><th>净份差</th><th>降水后差</th></tr></thead>
    <tbody>{Object.keys(moves).map(k => {
      const g = pair.decisions[k]
      return g ? <tr key={k}><th>{moves[k]}</th><td>{g.n}</td>
        <td>{fmt(g.model_net)}</td><td>{fmt(g.base_net)}</td>
        <td>{diff(g.model_net - g.base_net, 3)}</td><td>{diff(g.model_stress - g.base_stress, 3)}</td>
      </tr> : null
    })}</tbody>
  </table></div>
}

function Quality({ current, pair }: { current: Coverage, pair?: Pair }) {
  const m = pair?.model ?? current.metrics
  const delta = pair?.difference
  return <div className="fl-strip">
    <div><small>{pair ? '共同评分' : '可评分'}</small><strong>{m.n} <em>场</em></strong>
      <small>已出概率 {current.computed} 场</small></div>
    <div><small>五态对数损失</small><strong>{m.infinite ? '∞' : fmt(m.nll, 5)}</strong>
      <small>{delta ? <>差值 <b className={tone(delta.nll)}>{diff(delta.nll)}</b></> : '含没有选边的比赛'}</small></div>
    <div><small>模拟净份</small><strong>{m.n ? diff(m.net, 3) : '—'}</strong>
      <small>降水后 {m.n ? diff(m.stress, 3) : '—'}</small></div>
    <div><small>日末最大回撤</small><strong>{m.n ? fmt(m.drawdown) : '—'}</strong>
      <small>选边 {m.selected} · 跳过 {m.abstained}</small></div>
  </div>
}

function Methods({ doc, name, pick }: Omit<Props, 'open'>) {
  const [all, setAll] = useState(false)
  const { models, comparisons } = doc.evaluation
  const methods = ordered(Object.keys(models)).filter(k => all || k === name || !k.startsWith('swap_'))
  return <section className="fl-panel">
    <div className="fl-line"><h3>模型明细</h3>
      <label><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> 展开逐家替换</label></div>
    <div className="fl-scroll"><table className="fl-model-table">
      <thead><tr><th>预测模型</th><th>有效概率</th><th>对照</th><th>同场</th><th>损失差</th><th>Brier 差</th><th>RPS 差</th><th>净份差</th></tr></thead>
      <tbody>{methods.map(k => {
        const c = comparisons[k], v = models[k], d = c?.difference
        return <tr key={k} className={name === k ? 'active' : ''}>
          <th><button className="fl-link" onClick={() => pick(k)}>{label(k)}</button></th>
          <td>{v.computed}</td><td>{c ? label(c.anchor) : '基线'}</td><td>{c ? c.n : '—'}</td>
          {d && c.n ? <><td className={tone(d.nll)}>{diff(d.nll)}</td><td>{diff(d.brier)}</td>
            <td>{diff(d.rps)}</td><td>{diff(d.net, 3)}</td></> :
            <td colSpan={4} className="fl-muted">{!c ? '基线单独计分' : !v.computed ? '未能出值' : '无共同评分'}</td>}
        </tr>
      })}</tbody>
    </table></div>
    <p className="fl-note">各行的样本范围不同。Brier 为概率平方误差之和，RPS 衡量有序状态的累计概率误差。三项误差差值小于零表示改善。</p>
  </section>
}

function Diagnostics({ doc, current }: { doc: Report, current: Coverage }) {
  const { replacements, risk, uncertainty: u } = doc.evaluation
  return <section className="fl-panel fl-diagnostics">
    <h3>检验与限制</h3>
    <details open>
      <summary>时间与样本</summary>
      <p>竞彩单场修正对五家校准共有 {u.n} 场，分布于 {u.days_with_pairs} 个评分日。{u.blocks} 个完整有效四周块包含 {u.block_n} 场。{explain(u.reason)}。</p>
      {u.repeats > 0 && <p>配对重抽 {u.repeats} 次，日期区间 {u.day_interval?.map(x => fmt(x, 5)).join(' 至 ')}，四周块区间 {u.block_interval?.map(x => fmt(x, 5)).join(' 至 ')}。</p>}
      {Object.entries(u.leave_month_out).map(([m, v]) => <p key={m}>去掉完整月份 {m}，其余场次的损失差为 {diff(v)}。</p>)}
      <p>逐家替换须五项同时可用。按比赛计 {replacements.n} 场，平均损失差 {diff(replacements.nll)}。</p>
    </details>
    {risk.n > 0 && <details>
      <summary>分歧和置信度筛选</summary>
      <p>加权组合可评分 {risk.n} 场。只限制方向，完整概率照常计分。等场数比较为逐日事后诊断。</p>
      <div className="fl-scroll"><table>
        <thead><tr><th>方式</th><th>规则通过</th><th>匹配场数</th><th>匹配后损失</th></tr></thead>
        <tbody>{['selective', 'confidence'].map(k => <tr key={k}><th>{label(k)}</th>
          <td>{risk.accepted[k].n}</td><td>{risk.matched[k].n}</td><td>{fmt(risk.matched[k].nll, 5)}</td></tr>)}</tbody>
      </table></div>
    </details>}
    {current.calibration.length > 0 && <details>
      <summary>让球方胜率校准</summary>
      <p>按当前模型全部已评分非平手场次分组。最后一档含 100%。</p>
      <div className="fl-scroll"><table>
        <thead><tr><th>概率范围</th><th>场数</th><th>平均预测</th><th>实际胜率</th></tr></thead>
        <tbody>{current.calibration.map(b => <tr key={b.from}><th>{pct(b.from, 0)} 至 {pct(b.from + .1, 0)}</th>
          <td>{b.n}</td><td>{pct(b.predicted)}</td><td>{pct(b.observed)}</td></tr>)}</tbody>
      </table></div>
    </details>}
  </section>
}

export default function Overview({ doc, name, pick, open }: Props) {
  const { models, comparisons } = doc.evaluation
  const current = models[name], comparison = comparisons[name]
  if (!current) return <p className="fl-empty">这份报告还没有可展示的模型。可在「资料覆盖」中检查候选和排除原因。</p>
  const info = modelInfo[name] ?? '固定机构数量为五家，逐一把某一家替换为竞彩。结算继续使用平博。'
  return <>
    <section className="fl-panel fl-head-panel">
      <div className="fl-line">
        <div className="fl-pick"><ModelChooser options={Object.keys(models)} name={name} pick={pick}/>
          {comparison && <span>对照　<b>{label(comparison.anchor)}</b></span>}</div>
        {comparison && <span className="fl-muted">仅本模型可评分 {comparison.only_model} 场　仅对照 {comparison.only_base} 场</span>}
      </div>
      <p>{info}</p>
      <Quality current={current} pair={comparison} />
    </section>
    {(comparison?.n ?? current.metrics.n) > 0 ?
      <div className={comparison ? 'fl-columns' : ''}>
        <Trend rows={doc.rows} name={name} anchor={comparison?.anchor ?? name} open={open} key={name}/>
        {comparison && <Slices comparison={comparison}/>}
      </div> : <div className="fl-alert">没有共同可评分场次。{Object.entries(current.reasons).map(([k, n]) => explain(k) + ' ' + n).join('，')}</div>}
    {comparison && comparison.n > 0 && <details className="fl-panel">
      <summary>方向变化与净份分解</summary>
      <Decisions pair={comparison}/>
      <p className="fl-note">每次选边按一份衡量，原价与降水使用同一方向。每场的降水幅度见其封存记录。</p>
    </details>}
    <Methods doc={doc} name={name} pick={pick}/>
    <Diagnostics doc={doc} current={current}/>
  </>
}
