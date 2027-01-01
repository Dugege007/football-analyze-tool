import { useMemo, useRef, useState } from 'react'
import type { Report } from './report'
import { MAX_SIZE, parseLocal } from './report'
import type { Adaptive } from './adaptive'
import AdaptiveLab from './AdaptiveLab'
import adaptiveDemo from './adaptive-demo.json?raw'
import type { Rolling } from './rolling'
import RollingLab from './RollingLab'
import rollingDemo from './rolling-demo.json?raw'
import statsDemo from './stats-demo.json?raw'
import { at, explain, shortKey, team } from './labels'
import Overview from './Overview'
import Fixture from './Fixture'
import CoveragePage from './Coverage'
import demo from './demo.json?raw'
import './lab.css'

const tabs = ['模型对照', '单场复查', '资料覆盖']
const enabled = (doc: Report) => doc.evaluation.models.residual ? 'residual' : Object.keys(doc.evaluation.models)[0] ?? ''

function Viewer({ doc, wanted }: { doc: Report, wanted?: string }) {
  const target = wanted ? doc.rows.find(r => r.key === wanted) : undefined
  const rejected = wanted ? doc.days.flatMap(d => d.excluded).find(x => x.key === wanted) : undefined
  const initial = useMemo(() => target ?? doc.rows.findLast(r => r.models[enabled(doc)]?.p)
    ?? doc.rows.at(-1), [doc, target])
  const [tab, setTab] = useState(wanted || !doc.evaluation.models.residual ? 1 : 0)
  const [name, setName] = useState(() => enabled(doc))
  const [day, setDay] = useState(initial?.day ?? doc.days.at(-1)?.day ?? '')
  const [key, setKey] = useState(initial?.key)
  const [blocked, setBlocked] = useState(Boolean(wanted && !target))
  const [query, setQuery] = useState('')
  const dates = useMemo(() => [...new Set(doc.days.map(d => d.day))].sort(), [doc])
  const counts = useMemo(() => {
    const tally = new Map<string, number>()
    doc.rows.forEach(r => tally.set(r.day, (tally.get(r.day) ?? 0) + 1))
    return tally
  }, [doc])
  const options = doc.rows.filter(r => r.day === day)
  const row = options.find(r => r.key === key)
  const dayExcluded = doc.days.filter(d => d.day === day).flatMap(d => d.excluded)
  const search = query.trim().toLowerCase()
  const found = search ? doc.rows.filter(r =>
    [r.key, r.fixture, r.home, r.away].some(s => s.toLowerCase().includes(search))).slice(0, 60) : []
  const panel = useRef<HTMLDivElement>(null)
  function top() {
    panel.current?.scrollIntoView({block: 'start'})
  }
  function open(value: string, match?: string) {
    const daily = doc.rows.filter(r => r.day === value)
    const anchor = doc.evaluation.comparisons[name]?.anchor
    const choice = daily.find(r => r.models[name]?.p && (!anchor || r.models[anchor]?.p)) ?? daily[0]
    setDay(value)
    setKey(match ?? choice?.key)
    setQuery('')
    setTab(1)
    top()
  }
  function pick(next: string) {
    setName(next)
    top()
  }
  if (blocked) return <section className="fl-panel fl-welcome">
    <h2>{rejected ? '这场比赛已排除' : '报告中没有该场次'}</h2>
    <p>{wanted}{rejected ? ' · ' + explain(rejected.reason) : ' · 请核对比赛唯一键或更换报告。'}</p>
    <button className="fl-button" onClick={() => {setBlocked(false);setTab(0)}}>浏览整份报告</button>
  </section>
  if (!dates.length) return <p className="fl-empty">截至所选时刻没有已封存的比赛日。</p>
  return <div className="fl-view" ref={panel}>
    <nav className="fl-tabs" aria-label="报告视图">
      {tabs.map((s, i) => <button type="button" key={s} aria-pressed={tab === i}
        onClick={() => {setTab(i);setQuery('')}}>{s}</button>)}
      <span>{dates.length} 日　·　{doc.evaluation.summary.candidates} 场候选　·　{doc.evaluation.summary.paired} 场配对</span>
    </nav>
    {tab === 0 && <Overview doc={doc} name={name} pick={pick} open={open}/>}
    {tab === 1 && <>
      <div className="fl-toolbar">
        <select aria-label="竞彩日" value={day} onChange={e => open(e.target.value)}>
          {dates.map(d => <option value={d} key={d}>{d}　{counts.get(d) ?? 0} 场</option>)}
        </select>
        <select aria-label="比赛" value={key ?? ''} disabled={!row} onChange={e => {setKey(e.target.value);setQuery('')}}>
          {!options.length && <option value="">当日无转录场次</option>}
          {options.map(r => <option key={r.key} value={r.key}>{shortKey(r.key)}　{team(r.home)} 对 {team(r.away)}</option>)}
        </select>
        <div className="fl-search">
          <input type="search" aria-label="跨日查找" placeholder="查找场次、球队或编号" value={query}
            onKeyDown={e => {if (e.key === 'Escape') setQuery('')}}
            onChange={e => setQuery(e.target.value)}/>
        </div>
      </div>
      {search ? <div className="fl-panel fl-found">
        {!found.length && <p>没有匹配的比赛。</p>}
        {found.map(r => <button key={r.key} onClick={() => open(r.day, r.key)}>
          {r.day}　{shortKey(r.key)}　{team(r.home)} 对 {team(r.away)}</button>)}
        {found.length === 60 && <p>显示前 60 场，可输入更具体的比赛键。</p>}
      </div> : <>
        {row ? <Fixture key={row.key} doc={doc} row={row} name={name} pick={pick}/> :
          <p className="fl-empty">当日没有可转录场次。空日已保留。</p>}
        {dayExcluded.length > 0 && <details className="fl-panel">
          <summary>当日排除 {dayExcluded.length} 场</summary>
          {dayExcluded.map(x => <p key={x.key}>{x.key}　{explain(x.reason)}</p>)}
        </details>}
      </>}
    </>}
    {tab === 2 && <CoveragePage doc={doc} open={d => open(d)}/>}
  </div>
}

type State = { doc?: Report | Adaptive | Rolling, error?: string, loading?: boolean, file?: string, revision: number, example?: boolean }

function decode(json: string, file: string, revision: number): State {
  try {
    return { doc: parseLocal(json), file, revision, example: json === rollingDemo || json === statsDemo }
  } catch {
    return { error: '无法读取报告。请使用 forecast-lab/1、forecast-adaptive/1 或 forecast-rolling/1 格式的 JSON，核对版本、比赛和评分是否完整。', revision }
  }
}

export default function Lab({ initial, wanted }: {initial?: string, wanted?: string}) {
  const [state, setState] = useState<State>(() => initial ? decode(initial, '内嵌报告', 0) : { revision: 0 })
  const current = useRef(0)
  const chooser = useRef<HTMLInputElement>(null)
  const { doc, loading, error } = state
  async function load(file: File) {
    const request = ++current.current
    setState({ loading: true, revision: request })
    if (file.size > MAX_SIZE) {
      setState({ error: '文件超过 64 MiB，请按较短时段导出。', revision: request })
      return
    }
    try {
      const source = await file.text()
      if (current.current === request) setState(decode(source, file.name, request))
    } catch {
      if (current.current === request) setState({ error: '文件读取失败，请重新选择。', revision: request })
    }
  }
  return <main className="fl">
    <header className="fl-header">
      <div>
        <div className="fl-title"><h1>预测工作台</h1>
          {doc?.schema === 'forecast-rolling/1' ? <span className="fl-badge history">滚动模拟</span>
            : doc?.mode && <span className={'fl-badge ' + doc.mode}>{explain(doc.mode)}</span>}</div>
        <div className="fl-muted">{doc?.schema === 'forecast-rolling/1'
          ? <>{doc.rows[0].day} 至 {doc.rows.at(-1)!.day}　·　{state.file}</>
          : doc?.days.length ? <>{doc.days[0].day} 至 {doc.days.at(-1)!.day}　·　{state.file}</> :
          '只在本机读取，关闭页面后不保留文件'}</div>
      </div>
      <div className="fl-actions">
        {doc && <button className="fl-link" onClick={() => setState({revision: ++current.current})}>关闭报告</button>}
        <input ref={chooser} type="file" aria-label="选择本机报告" accept=".json,application/json" hidden
          onChange={e => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (file) void load(file)
          }}/>
        <button className="fl-button primary" onClick={() => chooser.current?.click()}>{doc ? '更换报告' : '打开本机报告'}</button>
      </div>
    </header>
    {error && <p className="fl-alert" role="alert">{error}</p>}
    {loading && <p className="fl-empty" role="status">正在本机核对概率和评分…</p>}
    {doc?.schema === 'forecast-adaptive/1' && <AdaptiveLab key={state.revision} doc={doc} wanted={wanted}/>}
    {doc?.schema === 'forecast-rolling/1' && <RollingLab key={state.revision} doc={doc} wanted={wanted} demo={!!state.example}/>}
    {doc?.schema === 'forecast-lab/1' && <>
      <p className="fl-context">{doc.mode === 'history'
        ? '使用已见历史资料，只用于复查。结果不能证明未来表现。'
        : doc.mode === 'live' ? '本机记录仍需独立核验来源和时点。'
        : '示例的球队、赔率和赛果均为虚构，仅演示功能。'}　报告截至 {at(doc.as_of)}（北京）</p>
      <Viewer key={state.revision} doc={doc} wanted={wanted}/>
    </>}
    {!doc && !loading && <section className="fl-panel fl-welcome">
      <h2>{wanted ? '按比赛键复查赛前判断' : '从一份赛前报告开始'}</h2>
      {wanted && <p>待查比赛　<code>{wanted}</code></p>}
      <p>打开本机导出的 JSON，查看每场截止时的概率、模型分歧与未出值原因。赛果可单独展开，跨月比较只使用共同场次。</p>
      <div className="fl-actions">
        <button className="fl-button" onClick={() => setState(decode(demo, '两日样例', ++current.current))}>查看两日合成样例</button>
        <button className="fl-button" onClick={() => setState(decode(adaptiveDemo, '自适应样例', ++current.current))}>查看自适应预测样例</button>
        <button className="fl-button" onClick={() => setState(decode(rollingDemo, '滚动样例', ++current.current))}>查看滚动模拟样例</button>
        <button className="fl-button" onClick={() => setState(decode(statsDemo, '统计样例', ++current.current))}>查看残缺统计样例</button>
      </div>
      <details><summary>生成完整跨月演示</summary>
        <p>在安装了 API 依赖的项目根目录运行，选择新目录和未使用的文件名。生成后用本页打开 demo.json。</p>
        <code>python api/scripts/forecast_lab.py demo --season --store data/lab-season --out data/lab-season/demo.json</code>
      </details>
    </section>}
    <footer>本机只读　·　研究用途　·　模拟结果不构成投注建议</footer>
  </main>
}
