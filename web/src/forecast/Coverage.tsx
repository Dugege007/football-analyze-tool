import { useState } from 'react'
import type { Counts, Report } from './report'
import { at, explain, label, ordered, pct } from './labels'

function CountsList({ items }: { items: Counts }) {
  return <dl className="fl-kv">{Object.entries(items).map(([k, n]) =>
    <div key={k}><dt>{explain(k)}</dt><dd>{n}</dd></div>)}</dl>
}

export default function CoveragePage({ doc, open }: { doc: Report, open: (day: string) => void }) {
  const { summary: s, models, uncertainty: u } = doc.evaluation
  const [filter, setFilter] = useState('')
  const excluded = doc.days.flatMap(d => d.excluded.map(v => ({ ...v, day: d.day })))
  const dates = [...new Set(doc.days.map(d => d.day))]
  const selected = excluded.filter(v => !filter || v.reason === filter)
  return <>
    <section className="fl-panel">
      <div className="fl-line"><h3>候选去向</h3><span>截至 {at(doc.as_of)} · 北京时间</span></div>
      <div className="fl-funnel">{[
        ['清单候选', s.candidates], ['可转录', doc.rows.length], ['同批配对', s.paired], ['配对且已核准', s.paired_statuses.confirmed ?? 0],
      ].map(([title, n]) => <div key={title}>
        <span>{title}</span><div className="fl-track"><i style={{ width: pct(Number(n) / (s.candidates || 1), 4) }}/></div>
        <b>{n}</b><span>{s.candidates ? pct(Number(n) / s.candidates) : '—'}</span>
      </div>)}</div>
      <p className="fl-note">同批配对要求五家与竞彩的胜平负报价齐全，并有平博实际双边水位。冷启动和模型缺项会进一步减少可评分场次。</p>
    </section>
    <div className="fl-columns">
      <section className="fl-panel">
        <h3>配对后的赛果状态</h3><CountsList items={s.paired_statuses}/>
        <details><summary>全部已转录场次</summary><CountsList items={s.statuses}/></details>
      </section>
      <section className="fl-panel">
        <h3>身份与资料缺口</h3>
        <CountsList items={s.exclusions}/><CountsList items={s.problems}/><CountsList items={s.missing}/>
        <p className="fl-note">已排除 {s.excluded} 场。机构缺项和资料问题可在同一场并存。</p>
      </section>
    </div>
    <section className="fl-panel">
      <div className="fl-line"><h3>模型可用性</h3><span>分母为 {doc.rows.length} 场已转录记录</span></div>
      <div className="fl-scroll"><table><thead><tr><th>模型</th><th>有效概率</th><th>可评分</th><th>主动跳过</th><th>未入组</th><th>未出值原因</th></tr></thead>
        <tbody>{ordered(Object.keys(models)).map(k => {
          const m = models[k]
          return <tr key={k}><th>{label(k)}</th><td>{m.computed}</td><td>{m.metrics.n}</td><td>{m.gated}</td>
            <td>{m.outside}</td><td className="fl-wrap">{Object.entries(m.reasons).map(([r, n]) => explain(r) + ' ' + n).join('、') || '—'}</td></tr>
        })}</tbody>
      </table></div>
    </section>
    {!!excluded.length && <details className="fl-panel">
      <summary>排除记录 · {excluded.length} 场</summary>
      <select aria-label="排除原因" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="">全部原因</option>{Object.keys(s.exclusions).map(x => <option key={x} value={x}>{explain(x)}</option>)}
      </select>
      <div className="fl-scroll fl-tall"><table><thead><tr><th>竞彩日</th><th>唯一键</th><th>排除原因</th></tr></thead>
        <tbody>{selected.map(x => <tr key={x.key}><th>{x.day}</th><td>{x.key}</td><td>{explain(x.reason)}</td></tr>)}</tbody>
      </table></div>
    </details>}
    <details className="fl-panel"><summary>逐日封存 · {dates.length} 日 · 日历缺口 {u.gaps} 日</summary>
      <div className="fl-scroll fl-tall"><table><thead><tr>
        <th>竞彩日</th><th>批次</th><th>训练场次</th><th>排除</th><th>本机封存</th><th>摘要前缀</th></tr></thead>
        <tbody>{doc.days.map(d => <tr key={d.seal}>
          <th><button className="fl-link" onClick={() => open(d.day)}>{d.day}</button></th>
          <td>{d.slot}</td><td>{d.trained}</td><td>{d.excluded.length}</td><td>{at(d.saved)}</td>
          <td><code>{d.seal.slice(0, 12)}</code></td></tr>)}</tbody>
      </table></div>
    </details>
  </>
}
