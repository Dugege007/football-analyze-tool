import { useState } from 'react'
import type { Day, Match, Model, Report } from './report'
import { ModelChooser } from './Overview'
import { at, diff, explain, fmt, label, lineText, modelInfo, ordered, pct, shortKey, side, states, team } from './labels'

export function Reasons({ row }: { row: Match }) {
  const issues = [...row.reasons]
  if (row.pin_problem) issues.push(row.pin_problem)
  if (row.missing.length) issues.push('缺报价 ' + row.missing.map(explain).join('、'))
  return issues.length ? <p className="fl-alert">{issues.map(explain).join(' · ')}</p> : null
}

function Factors({ model }: { model: Model }) {
  const details = model.detail
  const entries = Object.entries({
    n: '可用训练场', decisive: '有胜者场次', log_shift: '条件对数比修正', factor: '本场特征', gain: '修正系数', edge: '方向偏差',
    total_rate: '总进球期望', share: '大球有效占比', spread: '成员分歧',
    confidence: '最高状态概率', upper: '分歧上限', lower: '置信度下限', target: '目标覆盖率',
    rho_used: '低比分相关参数',
  }).filter(([k]) => typeof details[k] === 'number')
  const pairs = Object.entries({ expected: '惯常偏移', shift: '本场偏移', rates: '主客进球期望', recent: '两队近期场数' })
    .filter(([k]) => Array.isArray(details[k]) && details[k].length === 2 && details[k].every(x => typeof x === 'number'))
  const mix = details.weights && typeof details.weights === 'object' ? Object.entries(details.weights) : []
  if (!entries.length && !pairs.length && !mix.length) return null
  return <details className="fl-factors" open>
    <summary>模型依据</summary>
    <dl className="fl-kv">
      {entries.map(([k, title]) => <div key={k}><dt>{title}</dt>
        <dd>{fmt(details[k] as number, ['n', 'decisive'].includes(k) ? 0 : ['spread', 'upper'].includes(k) ? 7 : 4)}</dd></div>)}
      {pairs.map(([k, title]) => <div key={k}><dt>{title}</dt>
        <dd>{(details[k] as number[]).map(x => fmt(x, k === 'recent' ? 0 : 4)).join(' / ')}</dd></div>)}
      {mix.map(([k, value]) => typeof value === 'number' ? <div key={k}><dt>{label(k)}</dt><dd>{pct(value)}</dd></div> : null)}
    </dl>
    {pairs.some(([k]) => k === 'shift') && <p className="fl-note">偏移按主、客相对于平局的对数概率比计算。只修正超出惯常偏移的部分。</p>}
  </details>
}

function Evidence({ row, event }: {row: Match, event: Day}) {
  const quote = row.quote
  const pin = quote?.lines.pinnacle
  return <section className="fl-panel">
    <h3>赛前资料</h3>
    <dl className="fl-kv">
      <div><dt>训练冻结</dt><dd>{at(event.freeze)}</dd></div><div><dt>可见核准场次</dt><dd>{event.trained}</dd></div>
      <div><dt>名单首收</dt><dd>{row.listing ? at(row.listing.received) : '缺少凭据'}</dd></div>
      <div><dt>报价首收</dt><dd>{at(quote?.received)}</dd></div>
      <div><dt>决策截止</dt><dd>{at(row.cut)}</dd></div><div><dt>当时开球</dt><dd>{at(row.kickoff)}</dd></div>
      <div><dt>平博盘口</dt><dd>{lineText(row)}</dd></div>
      {pin && !row.pin_problem && <div><dt>主水 / 客水</dt><dd>{fmt(pin[1])} / {fmt(pin[2])}</dd></div>}
      <div><dt>压力扣减</dt><dd>{fmt(event.pressure)}</dd></div>
    </dl>
    {quote && <details>
      <summary>同批胜平负与盘口</summary>
      <div className="fl-scroll"><table><thead><tr><th>来源</th><th>主胜</th><th>平局</th><th>客胜</th><th>主让球</th></tr></thead>
        <tbody>{[...new Set([...Object.keys(quote.odds), ...Object.keys(quote.lines)])].map(k => {
          const h = quote.lines[k]?.[0]
          return <tr key={k}><th>{explain(k)}</th>{[0, 1, 2].map(j => <td key={j}>{fmt(quote.odds[k]?.[j], 2)}</td>)}
            <td>{h == null ? '—' : h / 4}</td></tr>
        })}</tbody>
      </table></div>
      {quote.total && <p>大小球 {quote.total[0] == null ? '—' : quote.total[0] / 4}　大 {fmt(quote.total[1])}　小 {fmt(quote.total[2])}</p>}
    </details>}
    {row.skipped.length > 0 && <p>未采用的资料　{row.skipped.map(explain).join('、')}</p>}
    <details><summary>封存与来源摘要</summary>
      <dl className="fl-kv fl-hash">
        <div><dt>唯一键</dt><dd>{row.key}</dd></div><div><dt>比赛标识</dt><dd>{row.fixture}</dd></div>
        <div><dt>批次</dt><dd>{event.slot}</dd></div><div><dt>本机封存时刻</dt><dd>{at(event.saved)}</dd></div>
        {quote && <><div><dt>报价来源</dt><dd>{quote.source}</dd></div><div><dt>报价原件</dt><dd>{quote.digest}</dd></div></>}
        {row.listing && <div><dt>收录原件</dt><dd>{row.listing.digest}</dd></div>}
        <div><dt>参数</dt><dd>{event.config}</dd></div><div><dt>程序</dt><dd>{event.program ?? '未记录'}</dd></div>
        <div><dt>训练集</dt><dd>{event.training}</dd></div><div><dt>输入</dt><dd>{event.input}</dd></div>
        <div><dt>封存</dt><dd>{event.seal}</dd></div>
      </dl>
    </details>
  </section>
}

function Distribution({ row, name, anchor, after }: {row: Match, name: string, anchor?: string, after: boolean}) {
  const m = row.models[name], other = anchor ? row.models[anchor] : null
  const score = after ? row.scores[name] : null
  return <section className="fl-panel">
    <div className="fl-line"><h3>{label(name)}</h3>{m && <b className="fl-tag">{side(m)}</b>}</div>
    <p>{modelInfo[name] ?? '固定五家数量，比较单一机构替换带来的差异。'}</p>
    {!m && <p className="fl-alert">本场未进入该模型的适用范围。请核对报价、身份和封存资料。</p>}
    {m?.outcome && <>
      <div className="fl-outcomes">{['主胜', '平局', '客胜'].map((s, i) =>
        <div key={s}><small>{s}</small><strong>{pct(m.outcome?.[i])}</strong></div>)}</div>
      <div className="fl-bar">{m.outcome.map((v, i) => <i key={i} style={{ width: pct(v, 4) }}/>)}</div>
    </>}
    {m?.p && <>
      <div className="fl-rule"><b>主队结算分布</b>{other?.p && <span>相对{label(anchor!)}的百分点差</span>}</div>
      <div className="fl-states">{states.map((s, i) => {
        const v = m.p![i], baseline = other?.p?.[i]
        return <div key={s} className={score?.state === i - 2 ? 'actual' : ''}>
          <span>{s}</span><span className="fl-track"><i style={{width: pct(v, 4)}}/></span><b>{pct(v)}</b>
          {baseline != null && <span>{diff((v - baseline) * 100, 2)} 点</span>}
        </div>
      })}</div>
      {m.values && <p className="fl-note">降水后单份期望　主 {diff(m.values[0], 3)}　客 {diff(m.values[1], 3)}</p>}
    </>}
    {m && <Factors model={m}/>}
    {after && <div className="fl-result">
      <b>赛后复查　{explain(row.status)}</b>
      {row.goals && <span>　{row.goals.join(' ∶ ')}</span>}
      {score && <p>主队{states[score.state + 2]}。损失 {score.nll == null ? '∞' : fmt(score.nll, 5)}，净份 {diff(score.net, 3)}，降水后 {diff(score.stress, 3)}。</p>}
      {row.available && <p>结果可见于 {at(row.available)}</p>}
      {row.feedback && <details><summary>赛果来源与核准记录</summary>
        <p>{row.feedback.source}　收到 {at(row.feedback.received)}　核准 {at(row.feedback.cleared)}</p>
        <code>{row.feedback.digest}</code>
      </details>}
    </div>}
  </section>
}

export default function Fixture({ doc, row, name, pick }: {
  doc: Report, row: Match, name: string, pick: (s: string) => void
}) {
  const [after, setAfter] = useState(false)
  const event = doc.days.find(d => d.seal === row.seal)!
  const methods = Object.keys(doc.evaluation.models)
  const anchor = doc.evaluation.comparisons[name]?.anchor
  return <>
    <section className="fl-panel fl-fixture">
      <div className="fl-line">
        <div><div className="fl-muted">{shortKey(row.key)}　·　{/^\d+$/.test(row.league) ? '赛事 ' + row.league : row.league}　·　{lineText(row)}</div>
          <h2>{team(row.home)} <small>对</small> {team(row.away)}</h2></div>
        <div className="fl-pick">
          {methods.length > 0 && <ModelChooser options={methods} name={name} pick={pick}/>}
          <button className="fl-button" aria-pressed={after} onClick={() => setAfter(!after)}>{after ? '隐藏赛果' : '查看赛果'}</button>
        </div>
      </div>
      <Reasons row={row}/>
    </section>
    <div className="fl-columns">
      <Distribution row={row} name={name} anchor={anchor} after={after}/>
      <Evidence row={row} event={event}/>
    </div>
    <section className="fl-panel">
      <div className="fl-line"><h3>同场模型</h3><span className="fl-muted">概率均按主队视角展示</span></div>
      <div className="fl-scroll"><table><thead><tr><th>模型</th><th>主胜</th><th>平局</th><th>客胜</th>
        <th>全赢</th><th>方向或原因</th>{after && <><th>损失</th><th>净份</th></>}</tr></thead>
        <tbody>{ordered(Object.keys(row.models)).map(k => {
          const m = row.models[k], s = row.scores[k]
          return <tr key={k} className={name === k ? 'active' : ''}>
            <th><button className="fl-link" onClick={() => pick(k)}>{label(k)}</button></th>
            {[0, 1, 2].map(j => <td key={j}>{pct(m.outcome?.[j])}</td>)}<td>{pct(m.p?.[4])}</td>
            <td>{side(m)}</td>{after && <><td>{s?.nll === null ? '∞' : fmt(s?.nll, 5)}</td><td>{fmt(s?.net)}</td></>}
          </tr>
        })}</tbody>
      </table></div>
      {!Object.keys(row.models).length && <p className="fl-empty">本场资料没有通过赛前检查。</p>}
    </section>
  </>
}
