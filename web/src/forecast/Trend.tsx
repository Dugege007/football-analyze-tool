import { useMemo, useState } from 'react'
import type { Match } from './report'
import { diff, fmt, label, tone } from './labels'

type Measure = 'net' | 'stress' | 'nll'
const fields: Record<Measure, string> = { net: '累计净份', stress: '降水后净份', nll: '平均损失' }

function series(rows: Match[], name: string, anchor: string, measure: Measure) {
  let a = 0, b = 0, count = 0
  const byDate = new Map<string, { day: string, a: number, b: number, count: number }>()
  for (const r of rows) {
    if (!r.scores[name] || !r.scores[anchor]) continue
    const x = r.scores[name][measure], y = r.scores[anchor][measure]
    if (x === null || y === null) return []
    a += x
    b += y
    count++
    const n = measure === 'nll' ? count : 1
    byDate.set(r.day, { day: r.day, a: a / n, b: b / n, count })
  }
  return [...byDate.values()]
}

export default function Trend({ rows, name, anchor, open }: {
  rows: Match[], name: string, anchor: string, open: (day: string) => void
}) {
  const [measure, setMeasure] = useState<Measure>('net')
  const [index, setIndex] = useState<number | null>(null)
  const points = useMemo(() => series(rows, name, anchor, measure), [rows, name, anchor, measure])
  const i = Math.min(index ?? points.length - 1, points.length - 1)
  const focus = points[i]
  const values = points.flatMap(p => [p.a, p.b])
  if (measure !== 'nll') values.push(0)
  const low = Math.min(...values), high = Math.max(...values)
  const pad = (high - low) * .08 || .1
  const x = (n: number) => points.length > 1 ? 6 + 688 * n / (points.length - 1) : 350
  const y = (v: number) => 8 + 192 * (high + pad - v) / (high - low + 2 * pad)
  const path = (key: 'a' | 'b') => points.map((p, j) => [x(j), y(p[key])].join(',')).join(' ')
  const digits = measure === 'nll' ? 4 : 2
  const delta = focus ? focus.a - focus.b : null
  return <section className="fl-panel fl-trend">
    <div className="fl-line">
      <h3>同场走势</h3>
      <div className="fl-seg">
        {(Object.keys(fields) as Measure[]).map(k => <button type="button" key={k}
          aria-pressed={measure === k} onClick={() => setMeasure(k)}>{fields[k]}</button>)}
      </div>
    </div>
    {focus ? <>
      <div className="fl-legend">
        <span><i />{label(name)} <b>{fmt(focus.a, digits)}</b></span>
        {name !== anchor && <><span><i className="base" />{label(anchor)} <b>{fmt(focus.b, digits)}</b></span>
          <span>差值 <b className={tone(measure === 'nll' ? delta : -delta!)}>{diff(delta, digits)}</b></span></>}
      </div>
      <div className="fl-chart">
        <div className="fl-scale">
          {[high, (low + high) / 2, low].map((n, j) => <span key={j}>{fmt(n, measure === 'nll' ? 2 : 1)}</span>)}
        </div>
        <svg viewBox="0 0 700 208" preserveAspectRatio="none" role="img" aria-label={fields[measure] + '逐日对照'}
          onPointerMove={e => {
            if (e.pointerType === 'touch') return
            const rect = e.currentTarget.getBoundingClientRect()
            setIndex(Math.max(0, Math.round((e.clientX - rect.left) / rect.width * (points.length - 1))))
          }}>
          {[high, (low + high) / 2, low].map((n, j) =>
            <line key={j} x1="0" x2="700" y1={y(n)} y2={y(n)} className="grid" />)}
          {measure !== 'nll' && <line x1="0" x2="700" y1={y(0)} y2={y(0)} className="zero" />}
          {name !== anchor && <polyline className="baseline" points={path('b')} />}
          <polyline className="model" points={path('a')} />
          <line className="guide" x1={x(i)} x2={x(i)} y1={1} y2={206} />
          {name !== anchor && <circle className="other" cx={x(i)} cy={y(focus.b)} r="4" />}
          <circle cx={x(i)} cy={y(focus.a)} r="5" />
        </svg>
        <div className="fl-axis"><span>{points[0].day.slice(5)}</span><span>{points.at(-1)!.day.slice(5)}</span></div>
      </div>
      <div className="fl-scrub">
        <input type="range" aria-label="走势日期" min={0} max={points.length - 1} value={i}
          aria-valuetext={focus.day} onChange={e => setIndex(Number(e.target.value))}/>
        <span>至 {focus.day} · {focus.count} 场</span>
        <button className="fl-link" onClick={() => open(focus.day)}>复查当日 →</button>
      </div>
    </> : <p className="fl-empty">暂无可比结果，或实际观测状态被分配了零概率。</p>}
  </section>
}
