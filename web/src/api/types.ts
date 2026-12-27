export type Direction = '主' | '客' | '不下注'

export interface JcInfo {
  id: string
  weekday?: string
  no: string
}

export interface Match {
  date: string
  weekday?: string
  scope: 'jingcai' | 'extra'
  jc: JcInfo | null
  competition?: {
    /** 来源文本，matches.competition_name，不改写。 */
    name?: string
    /**
     * 赛事规范名，与顶层 league_canonical 同值。
     * 缺编号或缺规范名时，接口回退为 name。
     */
    canonical?: string | null
    type?: string
    stage?: string
    /** 常用名尚未升格，或来源名与规范名都空时为 true。与顶层 league_pending_confirm 同值。 */
    league_pending_confirm?: boolean | null
  }
  kickoff_hour?: number
  kickoff_at?: string | null
  kickoff_minute_known?: boolean
  teams: {
    /** 来源文本，不改写。 */
    home: string
    away: string
    /** 主队规范名，与 home_team_canonical 同值。缺编号或缺规范名时回退 home。 */
    home_canonical?: string | null
    /** 客队规范名，与 away_team_canonical 同值。缺编号或缺规范名时回退 away。 */
    away_canonical?: string | null
  }
  /**
   * 主队、客队是否还认不出来。
   * 列表和详情接口都会返回；为 true 时队名旁显示待确认星号。
   * 字段缺席时，来源名与规范名都空则标星，否则只对已知临时名标星。接口显式为 false 时不标星。
   */
  teams_pending_confirm?: { home?: boolean | null; away?: boolean | null } | null
  /**
   * 与 competition.league_pending_confirm 一致。
   * 已升格的常用名不标星；临时名、尚未升格的来源名，以及来源名与规范名都空时标星。
   * league_id 不能单独决定这个布尔值。
   * 列表和详情返回 true 时，赛事名旁显示待确认星号。
   * 字段缺席时按同一口径兜底。接口显式为 false 时不标星。
   */
  league_pending_confirm?: boolean | null
  /**
   * 赛事规范名，与 competition.canonical 同值。
   * 缺编号或缺规范名时，接口回退为来源赛事名。
   * 字段缺席（旧响应）时，空值与未返回等价，待确认判断才改用赛事编号是否存在。
   */
  league_canonical?: string | null
  /** 主队显示名，与 teams.home_canonical 同值。缺常用名时回退来源队名，两边都空时回退名称组默认显示。 */
  home_team_canonical?: string | null
  /** 客队显示名，与 teams.away_canonical 同值。缺常用名时回退来源队名，两边都空时回退名称组默认显示。 */
  away_team_canonical?: string | null
  /** 主队同组其它名称。当前格子上的名称不在其中。旧接口没有这个字段。 */
  home_team_aliases?: readonly string[] | null
  /** 客队同组其它名称。当前格子上的名称不在其中。旧接口没有这个字段。 */
  away_team_aliases?: readonly string[] | null
  /** 与 teams_pending_confirm.home 同值。为 true 时主队旁显示待确认星号。字段缺席且来源名、规范名都空时也标星。 */
  home_team_pending_confirm?: boolean | null
  /** 与 teams_pending_confirm.away 同值。为 true 时客队旁显示待确认星号。字段缺席且来源名、规范名都空时也标星。 */
  away_team_pending_confirm?: boolean | null
  /**
   * 赛事编号。列表和详情已经返回。
   * 编号不是常用名升格。league_pending_confirm 缺席时，仍要看来源名或规范名是否已经升格；双方名都空时标星。
   */
  league_id?: number | string | null
  ids?: Record<string, unknown>
}

export interface Result {
  home_goals: number
  away_goals: number
  total_goals: number
  wdl: '胜' | '平' | '负'
  /** 主队红牌。null 为没取到，0 为确认没有，大于等于 1 为确认张数。旧响应可能没有这个字段。 */
  home_red_cards?: number | null
  /** 客队红牌。含义与 home_red_cards 相同。 */
  away_red_cards?: number | null
}

export interface AsianLineFull {
  home_water?: number | null
  handicap?: number | null
  away_water?: number | null
}

export interface AsianPhases {
  open?: number | AsianLineFull | null
  mid?: AsianLineFull | null
  close?: number | AsianLineFull | null
}

export interface JcHhadLine {
  goal_line?: string | number | null
  decision_line?: number | null
  current_line?: number | null
  post_decision_line_change?: boolean | null
  from_hist?: boolean | null
  home?: number | null
  draw?: number | null
  away?: number | null
  jc_1x2_incomplete?: boolean | null
  missing_reason?: string | null
}

export interface Odds {
  asian?: {
    macau?: AsianPhases
    crown?: AsianPhases
    william?: AsianPhases
    bet365?: AsianPhases
    [book: string]: AsianPhases | undefined
  }
  euro_home_win?: Record<string, { open?: number | null; close?: number | null }>
  jc_home_win?: { open?: number | null; close?: number | null }
  jc_hhad?: {
    open?: JcHhadLine | null
    mid?: JcHhadLine | null
    close?: JcHhadLine | null
  }
  _snap?: {
    open_at?: string | null
    mid_at?: string | null
    close_at?: string | null
  }
}

export interface StatsMetaEntry {
  source?: string | null
  as_of?: string | null
}

export interface StatsObsEntry {
  as_of?: string | null
  source?: string | null
  payload?: unknown
  quality?: string | null
  fetched_at?: string | null
  /** 仅源明确无伤停时 true；未采到不得写 true */
  known_empty?: boolean | null
}

export interface Stats {
  recent?: Record<string, unknown>
  h2h?: Record<string, unknown>
  rank?: {
    home?: number | null
    away?: number | null
    status?: 'unavailable' | 'insufficient' | null
    reason?: string | null
    reason_zh?: string | null
  }
  popularity_diff?: number | null
  support_proxy_odds?: number | null
  /** 未采到 = null；禁止把空当成 []+known_empty */
  injury?: unknown
  weather?: unknown
  /** 0.3.21：各 kind 的 source / as_of（如 manual_seed） */
  meta?: Partial<Record<'recent' | 'h2h' | 'rank' | 'injury' | 'weather' | 'popularity', StatsMetaEntry | null>> | null
  /** 0.3.21：stats_obs 最新行 */
  obs?: Partial<Record<string, StatsObsEntry | null>> | null
  [key: string]: unknown
}

export interface Meta {
  source_file?: string
  month?: string
  schema_version?: string
  pipeline?: string
  note?: string
}

export interface PredictionTiming {
  classification: 'replay' | 'forward'
  strategy: string
  issues: string[]
  stored_at?: string | null
  result_available_at?: string | null
  evidence?: {
    version?: string | null
    config_fingerprint?: string | null
    source?: string
    reimport?: boolean
    prediction_at?: string | null
    clock?: { jingcai_date?: string; kickoff_at?: string; decision_at?: string; time_inferred?: boolean }
    quotes?: Array<{
      book: string; point: string; origin: string; recorded_at?: string | null; fetched_at?: string | null
      witness?: { point: string; recorded_at: string; fetched_at: string }
      line?: number; handicap?: number; home_water?: number; away_water?: number
    }>
  } | null
}

export interface Prediction {
  timing?: PredictionTiming | null
  direction: Direction
  strategy: string
  settle_book: string
  rationale: string[]
  confidence?: number | null
  stake?: number | null
  stake_rule?: string | null
  produced_at?: string | null
  updated_at?: string | null
  message_sent_at?: string | null
  /** 0.3.19：旧冻结 S2 / N4 条目「触发依据是换算水位」（后端读出时加，不改库） */
  ledger_note?: string | null
  ledger_note_reason?: string | null
  /** 预留：后端标疑似泄漏时有值 */
  leak_suspect?: unknown
}

export interface MatchListItem {
  id: string
  match: Match
  has_prediction?: boolean
  direction?: Direction | null
  /** 列表赛果；后端补齐前可能缺，前端可回落详情 */
  result?: Result | null
  /** 0.3.24：该场冻结预测所用的正式方案代码；没有预测为空数组 */
  strategies?: string[]
  /** 0.3.26：正式方案冻结预测的各玩法方向（赛程页预测方向列与当日消息使用） */
  picks?: import('./pickFormat').Pick[]
}

export interface MatchListResponse {
  date: string
  scope: string
  items: MatchListItem[]
}

export interface MatchDetail {
  match: Match
  result: Result | null
  stats: Stats
  odds: Odds
  meta: Meta
}
