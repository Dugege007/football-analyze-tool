import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  Alert,
  Breadcrumb,
  Card,
  Col,
  Collapse,
  Descriptions,
  Empty,
  List,
  Row,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import { ArrowLeftOutlined } from '@ant-design/icons'
import {
  getMatch,
  getMatchOdds,
  getMatchPrediction,
  type DataSource,
} from '../api/client'
import { LEAK_SUSPECT_TAG, labelDataSource, labelDirection, labelSettleBook, readLedgerNote, readLeakSuspect } from '../labels'
import { DEFAULT_STRATEGY, STRATEGY_WHITELIST } from '../api/strategies'
import OddsWaterTimelineChart from '../components/OddsWaterTimelineChart'
import { HelpTip, LabelWithHelp } from '../components/HelpTip'
import { DisplayLeague, DisplayTeam } from '../components/DisplayName'
import { TeamNameWithRedCard } from '../components/RedCardBadge'
import { DecisionEvidence } from '../components/DecisionEvidence'
import { matchLabels } from '../names/matchLabels'
import { isCollectorEmpty } from '../sheet/types'
import { apiBase } from '../api/dataSource'
import { GfGaText, TonedText } from '../sheet2/fundCells'
import { FUND_DASH, goalsText, h2hLast6Text, injuryCell, popularityText, popularityTone, rankText, rankTone } from '../sheet2/fundamentals'
import '../sheet2/sheet2.css'
import type {
  AsianLineFull,
  AsianPhases,
  Direction,
  MatchDetail,
  Odds,
  Prediction,
} from '../api/types'

const { Title, Text } = Typography


function metaLabel(
  stats: MatchDetail['stats'],
  kind: 'recent' | 'h2h' | 'rank' | 'injury' | 'weather' | 'popularity',
): string | null {
  const m = stats.meta?.[kind]
  if (!m) return null
  const bits: string[] = []
  if (m.source === 'manual_seed') bits.push('手工底座')
  else if (m.source) bits.push(String(m.source))
  if (m.as_of) bits.push(`as_of ${m.as_of}`)
  return bits.length ? bits.join(' · ') : null
}

/** 伤停与数据表同一字面量：已知为空显示「无」，其余缺失显示「-」。有名单时详情显示完整名单。 */
function formatInjury(stats: MatchDetail['stats']): string {
  const cell = injuryCell(stats.injury, stats.obs?.injury?.known_empty === true)
  if (cell.text === '无' || cell.text === FUND_DASH) return cell.text
  return cell.detail ?? cell.text
}

const directionColor: Record<Direction, string> = {
  主: 'blue',
  客: 'orange',
  不下注: 'default',
}

function formatAsian(phase: AsianPhases | undefined, key: 'open' | 'mid' | 'close') {
  if (!phase) return '-'
  const v = phase[key]
  if (v == null) return '-'
  if (typeof v === 'number') return String(v)
  const line = v as AsianLineFull
  const parts = [
    line.home_water != null ? `主水 ${line.home_water}` : null,
    line.handicap != null ? `盘 ${line.handicap}` : null,
    line.away_water != null ? `客水 ${line.away_water}` : null,
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : '-'
}

export default function MatchDetailPage() {
  const { id = '' } = useParams()
  const matchId = decodeURIComponent(id)
  const [strategy, setStrategy] = useState(DEFAULT_STRATEGY)

  const [loading, setLoading] = useState(true)
  const [detail, setDetail] = useState<MatchDetail | null>(null)
  const [odds, setOdds] = useState<Odds | null>(null)
  const [prediction, setPrediction] = useState<Prediction | null>(null)
  const [source, setSource] = useState<DataSource>('mock')
  const [predError, setPredError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [timelineOpen, setTimelineOpen] = useState(true)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)

    Promise.all([
      getMatch(matchId, apiBase),
      getMatchOdds(matchId, apiBase).catch(() => null),
    ])
      .then(([d, o]) => {
        if (cancelled) return
        setDetail(d.data)
        setSource(d.source)
        setOdds(o?.data ?? d.data.odds)
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [matchId])

  useEffect(() => {
    let cancelled = false
    setPredError(null)
    setPrediction(null)
    getMatchPrediction(matchId, strategy, apiBase)
      .then((p) => {
        if (!cancelled) setPrediction(p.data)
      })
      .catch((e: Error) => {
        if (!cancelled) setPredError(e.message)
      })
    return () => {
      cancelled = true
    }
  }, [matchId, strategy])

  const asianRows = useMemo(() => {
    const asian = odds?.asian ?? {}
    return Object.entries(asian).map(([book, phases]) => ({
      key: book,
      book,
      open: formatAsian(phases, 'open'),
      mid: formatAsian(phases, 'mid'),
      close: formatAsian(phases, 'close'),
    }))
  }, [odds])

  if (loading) {
    return (
      <div style={{ textAlign: 'center', padding: 80 }}>
        <Spin size="large" />
      </div>
    )
  }

  if (error || !detail) {
    return <Empty description={error ?? '未找到比赛'} />
  }

  const { match, stats } = detail
  const labels = matchLabels(match)
  const h2h = (stats.h2h ?? {}) as Record<string, unknown>
  const h2hLast6 = (h2h.last6 ?? {}) as Record<string, number>
  const recent = (stats.recent ?? {}) as Record<string, unknown>
  const last6 = (recent.last6 ?? {}) as {
    home?: { gf?: number; ga?: number }
    away?: { gf?: number; ga?: number }
  }

  return (
    <Space direction="vertical" size="large" style={{ width: '100%' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <Breadcrumb
          items={[
            {
              title: (
                <Link to="/">
                  <ArrowLeftOutlined /> 赛程
                </Link>
              ),
            },
            { title: match.jc?.id ?? labels.home.text ?? match.teams.home },
          ]}
        />
        <Space wrap>
          <Link to={'/forecast-lab?match=' + encodeURIComponent(matchId)}>在预测工作台复查</Link>
          <Tag color={source === 'api' ? 'success' : 'warning'}>
            {labelDataSource(source)}
          </Tag>
        </Space>
      </div>

      <div>
        <Space align="center" wrap>
          {match.jc && <Tag color="geekblue">{match.jc.id}</Tag>}
          <Tag>
            <DisplayLeague name={labels.league} title={labels.leagueTitle} pending={labels.leaguePending} />
          </Tag>
          <Tag>{match.scope === 'jingcai' ? '竞彩' : '扩展'}</Tag>
        </Space>
        <Title level={3} style={{ marginTop: 8, marginBottom: 4 }}>
          <TeamNameWithRedCard side="home" result={detail.result}>
            <DisplayTeam label={labels.home} />
          </TeamNameWithRedCard>
          {' vs '}
          <TeamNameWithRedCard side="away" result={detail.result}>
            <DisplayTeam label={labels.away} />
          </TeamNameWithRedCard>
        </Title>
        <Text type="secondary">
          竞彩日 {match.date}
          {match.kickoff_hour != null ? ` · 开赛约 ${match.kickoff_hour}:00` : ''}
        </Text>
      </div>

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={14}>
          <Card title={<LabelWithHelp label="盘口" tip="依次显示各公司的初盘、中盘、临盘。" />} size="small">
            <Table
              size="small"
              pagination={false}
              dataSource={asianRows}
              locale={{ emptyText: '暂无亚盘' }}
              columns={[
                { title: '公司', dataIndex: 'book', width: 100 },
                { title: '初盘', dataIndex: 'open' },
                { title: '中盘', dataIndex: 'mid' },
                { title: '临盘', dataIndex: 'close' },
              ]}
            />
            {odds?.jc_home_win && (
              <Alert
                style={{ marginTop: 12 }}
                type="warning"
                showIcon
                title={
                  <LabelWithHelp
                    label="竞彩胜平负不完整"
                    tip="只有主胜赔率（来自主胜影子数据），缺少平和负的赔率，所以不当作完整的竞彩胜平负使用。数据表页对应位置显示灰字「竞彩胜平负不完整」。"
                  />
                }
              />
            )}
            {odds?.jc_hhad?.open && (
              <Alert
                style={{ marginTop: 12 }}
                type={isCollectorEmpty(odds.jc_hhad.open.missing_reason) ? 'warning' : 'info'}
                showIcon
                title={
                  isCollectorEmpty(odds.jc_hhad.open.missing_reason) ? (
                    <LabelWithHelp
                      label="竞彩让球：-"
                      tip="暂无竞彩官方让球数据：本地采集器未接通或尚未采集。决策时刻的让球线以数据表页的让球线和决策让球线为准。"
                    />
                  ) : (
                    <LabelWithHelp
                      label={`竞彩让球 ${odds.jc_hhad.open.goal_line ?? '-'}`}
                      tip="这里显示的是当前主表里的竞彩让球数据。"
                    />
                  )
                }
                description={
                  isCollectorEmpty(odds.jc_hhad.open.missing_reason)
                    ? undefined
                    : `胜 ${odds.jc_hhad.open.home ?? '-'} / 平 ${odds.jc_hhad.open.draw ?? '-'} / 负 ${odds.jc_hhad.open.away ?? '-'}${
                        odds.jc_hhad.open.post_decision_line_change
                          ? '；决策后让球线已变'
                          : ''
                      }`
                }
              />
            )}
          </Card>
        </Col>

        <Col xs={24} lg={10}>
          <Card title="交锋 / 近况 / 伤停" size="small">
            <Descriptions column={1} size="small">
              <Descriptions.Item label="排名">
                {stats.rank?.status === 'unavailable' || stats.rank?.status === 'insufficient' ? (
                  <Tooltip title={stats.rank.reason_zh || undefined}>
                    <span className="t-gray">无法获取</span>
                  </Tooltip>
                ) : (
                  <>
                    主 <TonedText text={rankText(stats.rank?.home)} tone={rankTone('home', stats.rank?.home)} /> / 客 <TonedText text={rankText(stats.rank?.away)} tone={rankTone('away', stats.rank?.away)} />
                  </>
                )}
                {metaLabel(stats, 'rank') ? <HelpTip tip={`数据来源：${metaLabel(stats, 'rank')}`} /> : null}
              </Descriptions.Item>
              <Descriptions.Item label="交锋场次">
                {String(h2h.matches ?? '-')}
                {metaLabel(stats, 'h2h') ? <HelpTip tip={`数据来源：${metaLabel(stats, 'h2h')}`} /> : null}
              </Descriptions.Item>
              <Descriptions.Item label={<LabelWithHelp label="交锋近6" tip="主队视角的进球和失球。" />}>
                <GfGaText text={h2hLast6Text(h2hLast6)} />
              </Descriptions.Item>
              <Descriptions.Item label="近6进失">
                主 <GfGaText text={goalsText(last6.home)} /> · 客 <GfGaText text={goalsText(last6.away)} />
                {metaLabel(stats, 'recent') ? <HelpTip tip={`数据来源：${metaLabel(stats, 'recent')}`} /> : null}
              </Descriptions.Item>
              <Descriptions.Item label="伤停">
                <Text type={stats.injury == null && stats.obs?.injury?.known_empty !== true ? 'secondary' : undefined}>
                  {formatInjury(stats)}
                </Text>
                {metaLabel(stats, 'injury') ? <HelpTip tip={`数据来源：${metaLabel(stats, 'injury')}`} /> : null}
              </Descriptions.Item>
              <Descriptions.Item label="人气差值">
                <TonedText text={popularityText(stats.popularity_diff)} tone={popularityTone(stats.popularity_diff)} />
                {metaLabel(stats, 'popularity') ? <HelpTip tip={`数据来源：${metaLabel(stats, 'popularity')}`} /> : null}
              </Descriptions.Item>
              <Descriptions.Item label="支持率代理">
                {stats.support_proxy_odds ?? '-'}
              </Descriptions.Item>
            </Descriptions>
          </Card>
        </Col>
      </Row>

      <Card title="赛前盘口／水位折线" size="small">
        <Collapse
          size="small"
          activeKey={timelineOpen ? ['timeline'] : []}
          onChange={(keys) => {
            const open = (Array.isArray(keys) ? keys : [keys]).includes('timeline')
            setTimelineOpen(open)
          }}
          items={[
            {
              key: 'timeline',
              label: (
                <LabelWithHelp label="查看亚盘盘口阶梯与水位走势" tip="默认显示平博，可以切换公司。" />
              ),
              children: (
                <OddsWaterTimelineChart
                  matchId={matchId}
                  kickoffAt={match.kickoff_at}
                  defaultBook="pinnacle"
                  active={timelineOpen}
                />
              ),
            },
          ]}
        />
      </Card>

      <Card
        title={
          <LabelWithHelp
            label="预测结论"
            tip={
              '方案方向仅供对照，不代表比赛结果。\n没有写明结算盘时，平博临盘优先，没有再用澳门。\n下面的结算盘口是这一行自己的记录。已经冻结的预测可能仍是澳门临盘，和没有写明时的默认口径不是一回事。'
            }
          />
        }
        size="small"
        extra={
          <Space wrap>
            <Select
              size="small"
              value={strategy}
              style={{ minWidth: 200 }}
              options={STRATEGY_WHITELIST.map((s) => ({
                value: s.value,
                label: s.ready ? s.label : `${s.label}（暂无数据）`,
                disabled: !s.ready,
              }))}
              onChange={setStrategy}
            />
            {prediction ? (
              <Tag color={directionColor[prediction.direction]}>{labelDirection(prediction.direction)}</Tag>
            ) : null}
            {prediction && readLedgerNote(prediction) ? (
              <Tooltip title={readLedgerNote(prediction)}>
                <Tag>台账备注</Tag>
              </Tooltip>
            ) : null}
            {prediction && readLeakSuspect(prediction).suspect ? (
              <Tooltip title={readLeakSuspect(prediction).reason ?? '后端标记疑似泄漏'}>
                <Tag style={{ color: '#8c8c8c' }}>{LEAK_SUSPECT_TAG}</Tag>
              </Tooltip>
            ) : null}
          </Space>
        }
      >
        {prediction ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <Descriptions column={{ xs: 1, sm: 2 }} size="small">
              <Descriptions.Item label="方案">{prediction.strategy}</Descriptions.Item>
              <Descriptions.Item label="结算盘口">{labelSettleBook(prediction.settle_book)}</Descriptions.Item>
              <Descriptions.Item label="置信度">
                {prediction.confidence ?? '-'}
              </Descriptions.Item>
            </Descriptions>
            <div>
              <Text type="secondary">依据要点</Text>
              <List
                size="small"
                dataSource={prediction.rationale.filter(item => typeof item === 'string')}
                renderItem={(item) => <List.Item>{item}</List.Item>}
                locale={{ emptyText: '暂无依据' }}
              />
            </div>
            <details>
              <summary style={{ cursor: 'pointer' }}>查看决策时点证据</summary>
              <DecisionEvidence timing={prediction.timing} />
            </details>
          </Space>
        ) : (
          <Empty description={predError ? `${predError}（${strategy}）` : '暂无预测'} />
        )}
      </Card>
    </Space>
  )
}
