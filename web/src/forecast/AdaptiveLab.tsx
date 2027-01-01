import { useMemo, useState } from 'react'
import { grades, kinds, late, routes, type Adaptive, type AdaptiveRow } from './adaptive'
import { fmt, pct, at, shortKey, team, providers, states } from './labels'
import { Comparison, Learning } from './AdaptiveAnalysis'
import { basis, cohorts, level, method, paths, words } from './adaptiveLabels'
import './adaptive.css'

const describe = (key: string) => Object.hasOwn(words, key) ? words[key] : key
const sides = ['主胜', '平局', '客胜']
function teams(r: AdaptiveRow) {
  return r.display ? [r.display.home, r.display.away] : r.names.map(s => s ? team(s) : '未识别')
}
function league(r: AdaptiveRow) { return r.display?.league ?? r.league ?? '赛事未标明' }

function Distribution({ p, labels }: {p: number[], labels: string[]}) {
  return <div className="af-probs">
    <div className="af-numbers">{p.map((v,i) => <div key={labels[i]}>
      <span><i className={'af-dot c'+i}/>{labels[i]}</span><strong>{pct(v)}</strong>
    </div>)}</div>
    <div className="af-striped" aria-hidden="true">{p.map((v,i) =>
      <i key={labels[i]} className={'c'+i} style={{width: pct(v, 5)}}/>)}</div>
  </div>
}

function Sources({row}: {row: AdaptiveRow}) {
  const e = row.evidence
  return <section className="fl-panel">
    <div className="fl-line"><h3>报价与资料质量</h3>
      <span className="fl-muted">{e.sources.length} 个上游　·　有效 {fmt(e.effective, 2)} 家</span></div>
    {e.sources.length ? <>
      <p>报价资料质量　<b>{fmt(e.quality*100, 1)} / 100</b></p>
      <div className="fl-scroll"><table>
        <thead><tr><th>上游</th><th>依据</th><th>实收时间</th><th>时效</th><th>同场一致</th><th>历史系数</th><th>报价内占比</th></tr></thead>
        <tbody>{e.sources.map(q => <tr key={q.family}>
          <td>{Object.hasOwn(providers, q.family) ? providers[q.family] : q.family}</td>
          <td>{q.market === 'integer' ? '整数让球 '+q.line : q.market === 'partial' ? '缺一项' : '普通三项'}
          {q.match < 1 && ' · 名称匹配'}{q.late && ' · 宽限'}</td>
          <td>{at(q.received).slice(5)}</td><td>{pct(q.freshness,0)}</td><td>{pct(q.agreement,0)}</td>
          <td>{fmt(q.trust,4)}</td><td>{pct(q.weight)}</td>
        </tr>)}</tbody>
      </table></div>
      {e.sources.map(q => q.market === 'partial' ? <p key={q.family}>{q.family} 缺少{sides[q.missing!]}。
        {q.price_history ? <>同源历史折算 {fmt(q.price_history,1)} 场。</> :
          <>暂无同源历史。</>}　估算 {pct(q.p[q.missing!])}</p>
        : q.market === 'integer' ? <p key={q.family}>来源为整数让球胜平负，主队让球数 {q.line}。
          {Math.abs(q.line!) >= 2 ? '让幅较深 · 估算证据有限' : '估算值'}</p> : null)}
    </> : <p>截止时没有可用的三项报价。</p>}
    {e.notes.length > 0 && <p className="af-note">{e.notes.map(describe).join(' · ')}</p>}
    {e.sources.length + e.target.length > 0 && <details><summary>核对原始数值与来源摘要</summary>
      {[...e.sources, ...e.target].map(q => <div className="af-proof" key={q.market+q.family}>
        <b>{q.source} / {q.family}</b>　{q.odds ? q.odds.map(v => v ?? '缺').join(' / ') : '亚洲档 '+q.line!/4}
        <br/>发布 {at(q.published)}　接收 {at(q.received)}{q.late && ' · 宽限'}<br/><code>{q.digest}</code>
      </div>)}
    </details>}
  </section>
}

function Detail({row, doc}: {row: AdaptiveRow, doc: Adaptive}) {
  const [space, setSpace] = useState<'three'|'five'>('three')
  const [model, setModel] = useState(row.three.market ? 'market' : 'adaptive')
  const models = row[space], p = models[model]
  const names = Object.keys(models).sort((a,b) => (row.shares[b] ?? 0) - (row.shares[a] ?? 0))
  const line = row.evidence.line
  const record = doc.days.find(d => d.day === row.day)!
  const score = row.loss[space]?.[model]
  return <div className="af-detail">
    <section className="fl-panel">
      <div className="fl-line"><small>{row.day}　{shortKey(row.key)}　·　{league(row)}</small>
        <span className={'af-quality '+row.confidence}>{level[row.confidence]}</span></div>
      <h2>{teams(row).join('　对　')}</h2>
      <small>北京开球 {at(row.kickoff)}　·　原截止 {at(row.cutoff)}{late(row) ? '　·　含宽限资料' : ''}</small>
      <p className="af-route"><b>{paths[row.route]}</b>　{basis[row.route]}</p>
      <div className="fl-line af-pick"><div className="af-switch">
        {(['three','five'] as const).map(s => <button key={s} type="button" aria-pressed={s===space}
          disabled={s==='five' && !Object.keys(row.five).length} onClick={() => {
            setSpace(s)
            if (!row[s][model]) setModel(row[s].adaptive ? 'adaptive' : Object.keys(row[s])[0])
          }}>{s === 'three' ? '胜平负' : '让球五态'}</button>)}
      </div><select aria-label="单场模型" value={model} onChange={e => setModel(e.target.value)}>
        {names.map(k => <option value={k} key={k}>{method[k]}</option>)}
      </select></div>
      <Distribution p={p} labels={space === 'three' ? sides : states}/>
      {models.market && models.adaptive && <div className="af-pair">
        <button className="fl-link" type="button" onClick={() => setModel(model === 'adaptive' ? 'market' : 'adaptive')}>
          切换到{model === 'adaptive' ? '实价等权' : '自适应融合'}
        </button>
        <span>融合减实价等权（百分点）　{models.adaptive.map((v,i) => fmt(100*(v-models.market[i]),2,true)).join(' / ')}</span>
      </div>}
      <p>{line === null ? '亚洲档缺失' :
        '亚洲档 '+(line === 0 ? '平手' : (line > 0 ? '主让 ' : '主受让 ')+Math.abs(line)/4)+'。'}
        {row.skipped.length > 0 && '未能反解五态的模型有'+row.skipped.map(k => method[k]).join('、')+'。'}
        {row.route === 'cold' && ' · 无有效预测'}</p>
      <details className="af-result">
        <summary>查看赛果与评分</summary>
        <p><b>{cohorts[row.result.kind]}</b>　{row.result.goals ? row.result.goals.join(' ∶ ') : '本场不计分'}
          {score && <>　负对数损失 {score.nll === null ? '∞' : fmt(score.nll, 5)}　Brier {fmt(score.brier, 5)}</>}</p>
        {row.result.versions.map((v, i) => <p key={i}>{cohorts[v.kind]}　{v.goals?.join(' ∶ ')}　{v.source}
          <br/>{v.received ? '收到 '+at(v.received) : '无收件时刻'}　{v.ready ? '反馈可用时点 '+at(v.ready) : '仅供复核'}</p>)}
      </details>
    </section>
    <section className="fl-panel">
      <div className="fl-line"><h3>融合依据</h3><small>最大分歧 {pct(row.spread)}</small></div>
      <p>{record.day} 零点已见 {record.verified} 场已核、{record.single} 场单源。
        主客同角色历史分别折算 {fmt(row.support[0],1)} 和 {fmt(row.support[1],1)} 场。</p>
      <div className="fl-scroll"><table><thead><tr><th>模型</th><th>起始份额</th><th>融合份额</th>
        <th>主胜</th><th>平局</th><th>客胜</th><th>同场反馈量</th></tr></thead>
        <tbody>{Object.keys(row.shares).sort((a,b) => row.shares[b]-row.shares[a]).map(k => <tr key={k}>
          <td><button type="button" className="fl-link" onClick={() => {setModel(k); setSpace('three')}}>{method[k]}</button></td>
          <td>{pct(row.prior[k])}</td><td><b>{pct(row.shares[k])}</b></td>
          {row.three[k].map((v,i) => <td key={i}>{pct(v)}</td>)}<td>{fmt(row.history[k],1)}</td>
        </tr>)}</tbody>
      </table></div>
    </section>
    <Sources row={row}/>
    {row.display && <small>队名及赛事来自单独提供的展示清单。</small>}
  </div>
}

function Matches({rows, wanted, doc}: {rows: AdaptiveRow[], wanted?: string, doc: Adaptive}) {
  const [key, setKey] = useState(wanted)
  const i = Math.max(0, rows.findIndex(r => r.key === key))
  const page = Math.floor(i / 12) * 12
  const chosen = rows[i]
  const days = [...new Set(rows.map(r => r.day))]
  return <div className="af-main">
    <aside className="fl-panel af-matches">
      <div className="fl-line"><b>场次</b><span>{i+1} / {rows.length}</span></div>
      <select className="af-date" value={chosen.day} aria-label="跳转至比赛日"
        onChange={e => setKey(rows.find(r => r.day === e.target.value)?.key)}>
        {days.map(d => <option key={d}>{d}</option>)}
      </select>
      <select className="af-drop" value={chosen.key} onChange={e => setKey(e.target.value)} aria-label="切换场次">
        {rows.map(r => <option key={r.key} value={r.key}>{r.day.slice(5)}　{shortKey(r.key)}　{teams(r).join(' 对 ')}</option>)}
      </select>
      <div className="af-list">
        {rows.slice(page, page+12).map(r => <button key={r.key} type="button" aria-pressed={r.key === chosen.key}
          onClick={() => setKey(r.key)}>
          <span>{r.day.slice(5)}　{shortKey(r.key)}　·　{paths[r.route]}</span>
          <b>{teams(r).join(' 对 ')}</b></button>)}
      </div>
      <div className="fl-line af-nav">
        <button className="fl-link" type="button" disabled={!i} onClick={() => setKey(rows[i-1].key)}>上一场</button>
        <button className="fl-link" type="button" disabled={i+1>=rows.length} onClick={() => setKey(rows[i+1].key)}>下一场</button>
      </div>
    </aside>
    <Detail key={chosen.key} row={chosen} doc={doc}/>
  </div>
}

const tabs = ['场次与依据','同场对照','权重学习']
export default function AdaptiveLab({doc, wanted}: {doc: Adaptive, wanted?: string}) {
  const [tab, setTab] = useState(0)
  const [route, setRoute] = useState('')
  const [query, setQuery] = useState('')
  const [month, setMonth] = useState('')
  const [kind, setKind] = useState('')
  const [grade, setGrade] = useState('')
  const [onlyLate, setOnlyLate] = useState(false)
  const [locate, setLocate] = useState(Boolean(wanted && !doc.rows.some(x => x.key === wanted)))
  const months = [...new Set(doc.days.map(d => d.day.slice(0,7)))]
  const overall = doc.evaluation.overall
  const filtered = useMemo(() => {
    const lookup = query.trim().toLowerCase()
    return doc.rows.filter(r => (!lookup ||
      [r.key,r.fixture,r.home,r.away,league(r),...teams(r)].some(s => s?.toLowerCase().includes(lookup)))
      && (!month || r.day.startsWith(month)) && (!kind || r.result.kind === kind)
      && (!grade || grade === r.confidence) && (!onlyLate || late(r)))
  },[doc,query,month,kind,grade,onlyLate])
  const visible = route ? filtered.filter(r => r.route === route) : filtered
  function reset() {setRoute(''); setMonth(''); setQuery(''); setKind(''); setGrade(''); setOnlyLate(false)}
  if (locate) return <section className="fl-panel fl-welcome">
    <h2>报告中没有该场次</h2><p>{wanted}　请检查比赛键或更换报告。</p>
    <button className="fl-button" onClick={() => setLocate(false)}>浏览整份报告</button>
  </section>
  return <div className="af">
    <p className="fl-context">自适应预测　·　{doc.mode === 'demo' ? '全部为虚构样例。' : '本机历史试算，不能证明未来表现。'}
      {doc.grace ? '独立宽限试验 '+doc.grace+' 分钟，使用晚到资料 '+overall.late+' 场。' : '按原截止计算。'}　时间为北京时间。</p>
    <div className="fl-view">
      <nav className="fl-tabs" aria-label="自适应报告视图">
        {tabs.map((t, i) => <button type="button" key={t} aria-pressed={tab === i} onClick={() => setTab(i)}>{t}</button>)}
        <span>{doc.days.length} 日　·　{doc.rows.length} 场　·　{overall.scored} 场可评价</span>
      </nav>
      {tab === 2 ? <Learning doc={doc}/> : <>
        <section className="fl-panel af-filters">
          <div className="af-bar">
            <input type="search" aria-label="查找比赛" placeholder="球队、赛事或场次编号" value={query}
              onChange={e => setQuery(e.target.value)}/>
            <select aria-label="月份" value={month} onChange={e => setMonth(e.target.value)}>
              <option value="">全部月份</option>{months.map(k => <option key={k}>{k}</option>)}
            </select>
            <select aria-label="赛果资料" value={kind} onChange={e => setKind(e.target.value)}>
              <option value="">全部赛果状态</option>{kinds.filter(k => overall.labels[k]).map(k =>
                <option key={k} value={k}>{cohorts[k]}</option>)}
            </select>
            <select aria-label="证据等级" value={grade} onChange={e => setGrade(e.target.value)}>
              <option value="">全部证据等级</option>{grades.map(k => <option key={k} value={k}>{level[k]}</option>)}
            </select>
            <button className="fl-link" onClick={reset}>重置筛选</button>
          </div>
          <div className="af-chips">
            {['',...routes.filter(r => overall.routes[r])].map(k => <button key={k} type="button"
              aria-pressed={k === route} onClick={() => setRoute(k)}>
              {k ? paths[k] : '全部'} <b>{k ? filtered.filter(r => r.route === k).length : filtered.length}</b>
            </button>)}
            {doc.grace>0 && <label><input type="checkbox" checked={onlyLate} onChange={e => setOnlyLate(e.target.checked)}/> 仅含宽限</label>}
          </div>
        </section>
        {!visible.length ? <p className="fl-empty">没有符合条件的比赛。可重置筛选或更换报告。</p> :
          tab === 0 ? <Matches rows={visible} wanted={wanted} doc={doc}/> :
          <Comparison rows={visible} verified={() => setKind('verified')} hasVerified={Boolean(overall.labels.verified)}/>}
      </>}
      <details className="fl-panel"><summary>运行依据与未合并资料　{doc.rejected.length + doc.omissions.length} 条</summary>
        <p>报告指纹　<code>{doc.source}</code></p>
        <p>程序指纹　<code>{doc.manifest.program}</code></p>
        <p>资料来自本机文件。原件未联网核验。</p>
        {doc.rejected.map((q,i) => <p key={i}>{q.source ?? '凭据不完整'} · {describe(q.reason)}　<code>{q.digest}</code></p>)}
        {doc.omissions.map((q,i) => <p key={i}>{q.key} · {describe(q.reason)}</p>)}
      </details>
    </div>
  </div>
}
