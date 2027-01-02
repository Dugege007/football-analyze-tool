import { useMemo, useState } from 'react'
import { at, diff, fmt, pct } from './labels'
import { mixes, summarize, statGroup, type StatBasis, type Rolling, type RollingRow } from './rolling'
import './rolling.css'

const methods = { fixed: '固定先验', overall: '总体学习', league: '按赛事学习', reference: '同场参照' }
const targets = ['主胜', '平局', '客胜']
const price = { accepted: '已接收，开球日结束后可学习', disabled: '零权重', late: '超过截止', absent: '暂无可见报价' }
const identity = (r: RollingRow) => {
  if (r.display) return r.display.home + ' 对 ' + r.display.away
  const info = r.history ?? r.statistics
  return info ? (info.home ?? '未知主队') + ' 对 ' + (info.away ?? '未知客队') : r.league
}
const name = (k: string, doc: Rolling) => {
  if (doc.stat_policy && k === 'paired') return '只用成对统计'
  if (doc.stat_policy && k === 'partial') return '纳入单边统计'
  return doc.history_policy && k === 'context' ? '赛事先验' : doc.history_policy && k === 'team' ? '球队实力' : k
}

const metrics: Record<string, string> = { shots: '射门', on_target: '射正', goals: '进球', corners: '角球', xg: '预期进球' }
const groups = { paired: '只有成对资料', single: '只有单边资料', mixed: '两类都有', none: '暂无历史' }
const count = (n: number) => n > 0 && n < .005 ? '<0.01' : fmt(n, 2)

function Evidence({basis}: {basis: StatBasis}) {
  const group = statGroup(basis)
  return <section className="roll-basis" aria-label="过去的技术统计">
    <h3>赛前技术统计依据 · {groups[group]}</h3>
    {group === 'none' ? <div>两队均无可用记录，两种方式沿用参照概率。</div> : <>
      <div>折算场数按「成对 / 单边」列出。正偏移偏向主队，负偏移偏向客队。</div>
      <div className="roll-scroll" tabIndex={0} role="region" aria-label="各项历史贡献">
        <table className="roll-score"><thead><tr><th>统计项</th><th>主队场数</th><th>客队场数</th><th>成对偏移</th><th>含单边偏移</th></tr></thead>
          <tbody>{Object.entries(basis.parts).map(([key, x]) =>
            <tr key={key}><th scope="row">{metrics[key]}</th>
              <td data-label="主队场数">{x.home.map(count).join(' / ')}</td>
              <td data-label="客队场数">{x.away.map(count).join(' / ')}</td>
              <td data-label="成对偏移">{diff(x.paired, 4)}</td>
              <td data-label="含单边偏移">{diff(x.partial, 4)}</td></tr>)}</tbody>
        </table>
      </div>
      <div>限幅后的对数偏移　成对 <b>{diff(basis.shifts.paired, 4)}</b>　含单边 <b>{diff(basis.shifts.partial, 4)}</b></div>
    </>}
  </section>
}

function Summary({rows, doc}: {rows: RollingRow[], doc: Rolling}) {
  const data = useMemo(() => summarize(rows), [rows])
  const [metric, setMetric] = useState<'nll' | 'brier'>('nll')
  const ref = doc.policy.reference
  const base = data.metrics.reference?.[metric]
  const candidates = Object.keys(data.candidates).sort((a, b) => Number(a !== ref) - Number(b !== ref))
  const metricLabel = metric === 'nll' ? 'NLL' : 'Brier'
  const line = (id: string, label: string, n: number, scored: number, value?: number, match?: number) => {
    const delta = value != null && match != null ? value - match : null
    return <tr key={id}><th scope="row">{label}</th><td data-label="计分 / 覆盖">{scored} / {n}</td>
      <td data-label={metricLabel}>{fmt(value, 5)}</td><td data-label="同场参照">{fmt(match, 5)}</td>
      <td data-label="误差差值">{diff(delta)}</td></tr>
  }
  const head = <thead><tr><th>方法</th><th>计分 / 覆盖</th><th>{metricLabel}</th>
    <th>同场参照</th><th>误差差值</th></tr></thead>
  return <section className="fl-panel">
    <div className="fl-line">
      <h2>同场误差</h2>
      <label className="fl-pick"><span>评分</span>
        <select aria-label="评分指标" value={metric} onChange={e => setMetric(e.target.value as 'nll' | 'brier')}>
          <option value="nll">NLL · 对数损失</option><option value="brier">Brier · 平方误差</option>
        </select>
      </label>
    </div>
    <p>参照为 <b>{name(ref, doc)}</b>。差值为本方法减参照，负值表示误差降低。每个候选只与自己覆盖并已计分的比赛比较。</p>
    {!data.scored ? <p role="status">这些比赛暂不可评分，可切换到单场复查看预测。</p> : null}
    <h3 className="roll-head">三种混合</h3>
    <div className="roll-scroll" tabIndex={0} role="region" aria-label="混合误差">
      <table className="roll-score">{head}<tbody>{mixes.map(k => line(k, methods[k], data.n, data.scored, data.metrics[k]?.[metric], base))}</tbody></table>
    </div>
    <h3 className="roll-head">候选模型</h3>
    <div className="roll-scroll" tabIndex={0} role="region" aria-label="候选误差">
      <table className="roll-score">{head}<tbody>{candidates.map(k => {
        const c = data.candidates[k]
        return line(k, name(k, doc) + (k === ref ? ' · 参照' : ''), c.n, c.scored, c[metric],
          metric === 'nll' ? c.reference_nll : c.reference_brier)
      })}</tbody></table>
    </div>
    <p>未决场次不计分。已能计分的记录等权比较，包括学习权重为零的反馈。覆盖差别较大时，应先核对缺席的场次。</p>
  </section>
}

function Match({r, doc}: {r: RollingRow, doc: Rolling}) {
  const [mix, setMix] = useState<(typeof mixes)[number]>('league')
  const ref = doc.policy.reference, basis = r.history, prediction = r.prediction[mix], f = r.feedback
  return <>
    <section className="fl-panel">
      <div className="fl-line">
        <div><h2>{r.key}</h2><small>{(r.history || r.statistics || r.display) && identity(r) + '　·　'}
          {r.display && r.display.league !== r.league ? r.display.league + ' · ' : '赛事 '}{r.league}</small></div>
        <label className="fl-pick"><span>混合方式</span>
          <select value={mix} aria-label="混合方式" onChange={e => setMix(e.target.value as typeof mix)}>
            {mixes.map(k => <option key={k} value={k}>{methods[k]}</option>)}
          </select>
        </label>
      </div>
      <p>业务日 {r.day}　·　判断时点 {at(r.produced)}　·　开球 {at(r.kickoff)}</p>
      <div className="roll-outcomes">{targets.map((label, i) =>
        <div key={label}><small>{label}</small><b>{pct(prediction.p[i], 2)}</b>
          <div className="roll-meter"><i style={{width:pct(prediction.p[i], 2)}}/></div>
          <small>参照 {pct(r.models[ref][i])}</small>
        </div>)}</div>
      {basis && <div className="roll-basis">
        <h3>球队历史</h3>
        <div>此前报价折算　主队 <b>{fmt(basis.home_mass, 1)}</b> 场　客队 <b>{fmt(basis.away_mass, 1)}</b> 场
          {'　'}本赛事 <b>{fmt(basis.league_mass, 1)}</b> 场　总体 <b>{fmt(basis.overall_mass, 1)}</b> 场</div>
        {!basis.home_mass && !basis.away_mass && <div>双方均无可用球队报价，球队实力先用赛事先验。</div>}
        <div>本场报价　{price[basis.price]}{basis.price === 'accepted' && ' · 学习权重 ' + pct(basis.strength)}。本场球队估计只使用过去的报价。</div>
      </div>}
      {r.statistics && <Evidence basis={r.statistics}/>}
      <h3 className="roll-head">候选与本场份额</h3>
      <div className="roll-scroll" tabIndex={0} role="region" aria-label="本场候选概率">
        <table className="roll-share"><thead><tr><th>候选</th><th>主胜</th><th>平局</th><th>客胜</th><th>份额</th><th>本赛事 / 总体</th></tr></thead>
          <tbody>{Object.keys(doc.policy.priors).map(k => {
            const p = Object.hasOwn(r.models, k) ? r.models[k] : undefined
            const n = Object.hasOwn(r.prediction.support, k) ? r.prediction.support[k] : undefined
            return <tr key={k}><th scope="row">{name(k, doc)}{k === ref && ' · 参照'}</th>
              {p ? <>{p.map((x, i) => <td data-label={targets[i]} key={i}>{pct(x)}</td>)}
                <td data-label="份额"><b>{pct(prediction.shares[k])}</b></td>
                <td data-label="本赛事 / 总体">{n ? fmt(n.league,1) + ' / ' + fmt(n.overall,1) : '—'}</td></>
                : <td colSpan={5}>本场未提供</td>}
            </tr>
          })}</tbody>
        </table>
      </div>
      <p>最后一列为此前有参照、且反馈已可用于学习的折算场数。{doc.learning_clock === 'issued-day'
        ? `只用 ${r.produced.slice(0, 10)} 北京时间零点之前可学习的反馈。`
        : '统计截止到业务日零点之前。'}</p>
      {f ? <details key={r.key}>
        <summary>展开本场赛果和反馈</summary>
        <p>实际 <b>{targets[f.actual]}</b>　·　学习权重 {pct(f.strength)}
          {'　'}{!f.strength && '本场只评分，不更新后续份额。'}</p>
        <p>实收 {at(f.received)}　·　核准或实收 {at(f.cleared)}　·　可计分 {at(f.ready)}</p>
        <p>{methods[mix]}　NLL {fmt(r.scores?.[mix].nll,5)}　Brier {fmt(r.scores?.[mix].brier,5)}</p>
      </details> : <p>截至报告时刻，尚无可计分的赛果。</p>}
    </section>
  </>
}

function Review({rows, doc, wanted}: {rows: RollingRow[], doc: Rolling, wanted?: string}) {
  const [query, search] = useState('')
  const [key, choose] = useState(wanted ?? '')
  const q = query.trim().toLowerCase()
  const choices = q ? rows.filter(r => [r.day, r.league, r.key, r.history?.home, r.history?.away,
    r.statistics?.home, r.statistics?.away,
    r.display?.home, r.display?.away, r.display?.league]
    .some(v => v?.toLowerCase().includes(q))) : rows
  const index = Math.max(0, choices.findIndex(r => r.key === key))
  const row = choices[index]
  const offset = Math.min(Math.max(0, choices.length - 100), Math.max(0, index - 50))
  return <>
    <div className="fl-panel roll-find">
      <input type="search" aria-label="查找滚动比赛" placeholder="比赛键、球队、赛事或日期"
        value={query} onChange={e => search(e.target.value)}/>
      {row && <><select aria-label="比赛" value={row.key} onChange={e => choose(e.target.value)}>
        {choices.slice(offset, offset + 100).map(r =>
          <option key={r.key} value={r.key}>{r.key}　{identity(r)}</option>)}
      </select>
      <div className="fl-actions">
        <button className="fl-link" disabled={!index} onClick={() => choose(choices[index-1].key)}>上一场</button>
        <small>{index+1} / {choices.length}</small>
        <button className="fl-link" disabled={index+1 === choices.length} onClick={() => choose(choices[index+1].key)}>下一场</button>
      </div></>}
    </div>
    {row ? <Match r={row} doc={doc}/> : <p className="fl-empty">没有匹配的比赛，请调整查找条件。</p>}
  </>
}

export default function RollingLab({doc, wanted, demo}: {doc: Rolling, wanted?: string, demo: boolean}) {
  const [month, setMonth] = useState('')
  const [league, setLeague] = useState('')
  const [tab, setTab] = useState(wanted ? 1 : 0)
  const [status, setStatus] = useState('')
  const [quote, setQuote] = useState('')
  const [coverage, setCoverage] = useState('')
  const [timing, setTiming] = useState('')
  const issued = doc.learning_clock === 'issued-day'
  const obs = doc.observations
  const rows = useMemo(() => doc.rows.filter(r => (!month || r.day.startsWith(month)) &&
    (!league || r.league === league) && (!quote || r.history?.price === quote) &&
    (!coverage || (r.statistics && statGroup(r.statistics) === coverage)) &&
    (!timing || (r.produced.slice(0, 10) < r.day ? 'early' : 'same') === timing) &&
    (!status || (status === 'pending' ? !r.feedback :
      status === 'scored' ? r.feedback : status === 'only' ? r.feedback?.strength === 0 :
      status === 'full' ? r.feedback?.strength === 1 : r.feedback && r.feedback.strength > 0 && r.feedback.strength < 1))),
    [doc, month, league, status, quote, coverage, timing])
  const scored = rows.filter(r => r.scores).length
  const missing = wanted && !doc.rows.some(r => r.key === wanted)
  const leagues = useMemo(() => {
    const labels = new Map<string, string>()
    for (const row of doc.rows) {
      if (row.display && row.display.league !== row.league && !labels.has(row.league)) labels.set(row.league, row.display.league)
    }
    return labels
  }, [doc])
  return <div className="fl-view">
    <p className="fl-context">{demo ? '虚构示例，仅演示按日更新和候选缺席。' : '本机滚动模拟，外部预测的来源和时钟请与原件核对。'}
      {'　'}截至 {at(doc.at)}（北京）{issued && '。月份按比赛业务日归属，学习按实际判断日截止。'}</p>
    {missing && <p role="alert" className="fl-alert">报告中没有 {wanted}，下方显示当前筛选的比赛。</p>}
    <div className="fl-tabs">{['模型对照','单场复查'].map((t, i) =>
      <button key={t} aria-pressed={tab === i} onClick={() => setTab(i)}>{t}</button>)}
      <span>{issued ? '按判断日零点更新' : '按业务日零点更新'}</span>
    </div>
    <section className="fl-panel roll-filter">
      <label>月份<select aria-label="月份" value={month} onChange={e => setMonth(e.target.value)}>
        <option value="">全部月份</option>
        {Object.keys(doc.months).sort().map(k => <option key={k}>{k}</option>)}
      </select></label>
      <label>赛事<select aria-label="赛事" value={league} onChange={e => setLeague(e.target.value)}>
        <option value="">全部赛事</option>
        {Object.keys(doc.leagues).sort().map(k => <option key={k} value={k}>{leagues.has(k) ? leagues.get(k) + ' · ' + k : k}</option>)}
      </select></label>
      <label>反馈<select aria-label="反馈状态" value={status} onChange={e => setStatus(e.target.value)}>
        <option value="">全部反馈</option><option value="scored">已计分</option><option value="pending">未决</option>
        <option value="only">只评分</option><option value="partial">降权学习</option><option value="full">全权学习</option>
      </select></label>
      {issued && <label>判断时间<select aria-label="判断时间" value={timing} onChange={e => setTiming(e.target.value)}>
        <option value="">全部判断</option><option value="early">提前判断</option><option value="same">业务日内判断</option>
      </select></label>}
      {doc.history_policy && <label>当场报价<select aria-label="当场报价" value={quote} onChange={e => setQuote(e.target.value)}>
        <option value="">全部状态</option><option value="accepted">截止前收到</option>
        <option value="absent">未收到</option><option value="late">迟到</option><option value="disabled">零权重</option>
      </select></label>}
      {doc.stat_policy && <label>统计依据<select aria-label="统计依据" value={coverage} onChange={e => setCoverage(e.target.value)}>
        <option value="">全部资料</option>
        {Object.entries(groups).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select></label>}
      <div role="status"><b>{rows.length} 场</b><small>计分 {scored}　未决 {rows.length - scored}</small></div>
    </section>
    {obs && doc.stat_policy && <p className="fl-context">全档可见观测 {obs.visible} 场，零权 {obs.disabled} 场。
      其余逐项计数，成对 {obs.paired}、单边 {obs.single}、缺项 {obs.missing}，无效单元 {obs.invalid_cells}。
      单边权重 {pct(doc.stat_policy.single_weight)}。上方筛选只影响预测比较。</p>}
    {!rows.length ? <p className="fl-empty">没有符合条件的比赛，请调整筛选条件。</p> :
      tab === 0 ? <Summary doc={doc} rows={rows}/> : <Review doc={doc} rows={rows} wanted={wanted}/>}
  </div>
}
