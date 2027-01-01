import { useState } from 'react'
import { experts, methods, metric, outcome, error, type Adaptive, type AdaptiveRow, type Loss, type Space } from './adaptive'
import { method } from './adaptiveLabels'
import { diff, fmt, pct, tone } from './labels'

function compare(rows: AdaptiveRow[], space: Space, name: string, anchor: string) {
  const a: Loss[] = [], b: Loss[] = []
  let extra = 0, lost = 0, covered = 0
  for (const r of rows) {
    if (r[space][name]) covered++
    const left = r.loss[space]?.[name], right = r.loss[space]?.[anchor]
    if (left && right) {
      a.push(left)
      b.push(right)
    } else if (left) extra++
    else if (right) lost++
  }
  const base = metric(b), model = metric(a)
  return {name, covered, extra, lost, model, base, delta: model.nll === null || base.nll === null ? null : model.nll-base.nll,
    brier: model.brier === null || base.brier === null ? null : model.brier-base.brier}
}
const show = (m: ReturnType<typeof metric>) => m.infinite ? '∞' : fmt(m.nll,5)
const delta = (v: number | null) => <b className={tone(v)}>{diff(v,6)}</b>

export function Comparison({rows, verified, hasVerified}: {
  rows: AdaptiveRow[], verified: () => void, hasVerified: boolean,
}) {
  const [space, setSpace] = useState<Space>('three')
  const [anchor, setAnchor] = useState('market')
  const [candidate, setCandidate] = useState('adaptive')
  const options = methods.filter(k => rows.some(r => r[space][k]))
  const left = options.includes(candidate) ? candidate : options[0]
  const base = options.includes(anchor) ? anchor : options.includes('global') ? 'global' : options[0]
  const picked = compare(rows, space, left, base)
  const items = options.map(k => compare(rows, space, k, base))
  const months = [...new Set(rows.map(r => r.day.slice(0,7)))]
  const grouped = months.map(month => ({month, ...compare(rows.filter(r => r.day.startsWith(month)), space, left, base)}))
  const range = Math.max(.00001, ...grouped.map(g => Math.abs(g.delta ?? 0)))
  return <>
    <section className="fl-panel">
      <div className="fl-line">
        <h2>共同场次误差</h2>
        <div className="af-switch">
          <button aria-pressed={space === 'three'} onClick={() => setSpace('three')}>胜平负</button>
          <button aria-pressed={space === 'five'} onClick={() => setSpace('five')}>让球五态</button>
        </div>
      </div>
      <div className="af-pick fl-actions">
        <span>当前 {rows.length} 场，已核 {rows.filter(r => r.result.kind==='verified').length} 场</span>
        {hasVerified && <button className="fl-link" onClick={verified}>只看已核准</button>}
      </div>
      {options.length ? <>
        <div className="af-pick fl-actions">
          <label>候选　<select value={left} aria-label="对照候选" onChange={e => setCandidate(e.target.value)}>
            {options.map(k => <option value={k} key={k}>{method[k]}</option>)}</select></label>
          <label>参照　<select value={base} aria-label="参照模型" onChange={e => setAnchor(e.target.value)}>
            {options.map(k => <option value={k} key={k}>{method[k]}</option>)}</select></label>
        </div>
        <div className="af-measures">
          <span>共同可评<b>{picked.model.n} 场</b></span>
          <span>候选损失<b>{show(picked.model)}</b></span>
          <span>参照损失<b>{show(picked.base)}</b></span>
          <span>损失差{delta(picked.delta)}</span>
        </div>
        <p>仅候选可评 {picked.extra} 场　·　仅参照可评 {picked.lost} 场</p>
        {!picked.model.n && <p className="af-note">没有共同的有效赛果。可以看覆盖，当前无法比较误差。</p>}
        {picked.model.n > 0 && <div className="af-monthly" aria-label="分月共同场次损失差">
          {grouped.map(g => <div key={g.month}><span>{g.month}　{g.model.n} 场</span>
            <span className="af-axis" aria-hidden="true"><i className={tone(g.delta)} style={{
              width: pct(Math.abs(g.delta ?? 0)/range/2,3), left: pct(.5+Math.min(g.delta ?? 0,0)/range/2,3),
            }}/></span>{delta(g.delta)}</div>)}
        </div>}
      </> : <p className="af-note">所选场次没有可用的让球五态。需要真实亚洲档位及可反解的概率。</p>}
    </section>
    {options.length > 0 && <section className="fl-panel">
      <h3>各模型对{method[base]}</h3>
      <div className="fl-scroll"><table><thead><tr><th>候选</th><th>出值</th><th>共同可评</th><th>仅候选</th>
        <th>仅参照</th><th>候选损失</th><th>参照损失</th><th>损失差</th><th>Brier 差</th></tr></thead>
        <tbody>{items.map(x => <tr key={x.name} className={x.name===left ? 'af-selected' : ''}>
          <td><button className="fl-link" onClick={() => setCandidate(x.name)}>{method[x.name]}</button></td>
          <td>{x.covered}</td><td>{x.model.n}</td><td>{x.extra}</td><td>{x.lost}</td>
          <td>{show(x.model)}</td><td>{show(x.base)}</td><td>{delta(x.delta)}</td><td>{delta(x.brier)}</td>
        </tr>)}</tbody></table></div>
    </section>}
  </>
}

function GridScores({doc, name}: {doc: Adaptive, name: string}) {
  const rows = doc.rows.filter(r => r.result.kind === 'verified' && r.variants[name])
  const values = [...doc.policy.weights.map(v => pct(v,1)), '滚动学习'].map((title,i) => {
    const scores = rows.map(r => error(r.variants[name][i] ?? r.three[name], outcome(r.result.goals!)))
    return {title, ...metric(scores)}
  })
  return <section className="fl-panel"><h3>{method[name]} · 已核准赛果对照</h3>
    <p>整份报告　·　共同可评 {rows.length} 场</p>
    {rows.length > 0 && <div className="fl-scroll"><table>
      <thead><tr><th>单源权重</th><th>负对数损失</th><th>对零权重</th><th>Brier</th></tr></thead>
      <tbody>{values.map((v,i) => <tr key={i} className={i===values.length-1 ? 'af-selected' : ''}>
        <td>{v.title}</td><td>{show(v)}</td>
        <td>{delta(v.nll === null || values[0].nll === null ? null : v.nll-values[0].nll)}</td>
        <td>{fmt(v.brier,5)}</td>
      </tr>)}</tbody>
    </table></div>}
  </section>
}

export function Learning({doc}: {doc: Adaptive}) {
  const [name, setName] = useState('teams')
  const [index, setIndex] = useState(doc.days.length-1)
  const d = doc.days[index]
  const mix = d.label_mix[name]
  const x = (i: number) => doc.days.length === 1 ? 500 : 1000*i/(doc.days.length-1)
  const points = doc.days.map((r, i) => [x(i), 100*(1-r.label_mix[name].mean)].join(',')).join(' ')
  return <>
    <section className="fl-panel">
      <div className="fl-line"><h2>单源比分的学习权重</h2>
        <select aria-label="训练模型" value={name} onChange={e => setName(e.target.value)}>
          {experts.map(k => <option key={k} value={k}>{method[k]}</option>)}</select></div>
      <p>资料截至 {d.day} 北京时间零点。</p>
      <div className="af-measures">
        <span>预测日<b>{d.day}</b></span>
        <span>已核 / 单源<b>{d.verified} / {d.single}</b></span>
        <span>学习反馈量<b>{fmt(mix.history,1)}</b></span>
        <span>档位均值<b>{pct(mix.mean,2)}</b></span>
      </div>
      <div className="af-series">
        <div aria-hidden="true"><span>100%</span><span>50%</span><span>0%</span></div>
        <svg role="img" aria-label={method[name]+'逐日单源权重'} viewBox="0 0 1000 100" preserveAspectRatio="none">
          {[0,50,100].map(v => <path key={v} d={'M0 '+v+' H1000'} stroke="#dce5eb" vectorEffect="non-scaling-stroke"/>)}
          <polyline points={points} fill="none" stroke="#006d68" strokeWidth="2.5" vectorEffect="non-scaling-stroke"/>
          <path d={'M'+x(index)+' 0 v100'} stroke="#145aa5" strokeWidth="2" vectorEffect="non-scaling-stroke"/>
        </svg>
        <input type="range" min={0} max={doc.days.length-1} value={index} disabled={doc.days.length===1}
          aria-label="预测日" aria-valuetext={d.day} onChange={e => setIndex(Number(e.target.value))}/>
        <div><span>{doc.days[0].day}</span><span>{doc.days.at(-1)!.day}</span></div>
      </div>
      <div className="fl-scroll"><table>
        <thead><tr><th>单源权重</th><th>该档份额</th><th>训练场次</th><th>训练权重和</th><th>有效样本量</th></tr></thead>
        <tbody>{d.grid.map((g,i) => <tr key={i}>
          <td>{pct(g.single,1)}</td><td>{pct(mix.shares[i],2)}</td><td>{g.used}</td>
          <td>{fmt(g.mass,1)}</td><td>{fmt(g.effective,1)}</td>
        </tr>)}</tbody></table></div>
    </section>
    <GridScores doc={doc} name={name}/>
  </>
}
