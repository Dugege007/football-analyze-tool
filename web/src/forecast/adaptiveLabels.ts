export const method: Record<string,string> = {
  adaptive:'自适应融合', market:'实价等权', weighted:'来源加权', bias:'偏差校正', estimate:'缺价估算',
  teams:'球队战绩', poisson:'进球模型', global:'整体频率',
}
export const level: Record<string,string> = { high:'证据较强', medium:'证据一般', low:'证据有限', none:'没有依据' }
export const paths: Record<string,string> = {
  multi:'多家实价', single:'单家实价', estimate:'缺价估算', teams:'战绩回退', global:'整体频率', cold:'冷启动',
}
export const cohorts: Record<string,string> = {
  verified:'已核准', single:'单源比分', review:'仅供复核', withdrawn:'已撤销', pending:'未决', conflict:'比分冲突',
}
export const basis: Record<string,string> = {
  multi:'普通胜平负报价', single:'普通胜平负报价',
  estimate:'普通三项不完整 · 估算值', teams:'缺价 · 已有同角色历史',
  global:'缺价 · 无同角色历史', cold:'缺价 · 暂无历史反馈 · 仅参考',
}
export const words: Record<string,string> = {
  identity:'身份不符', result_identity:'比分身份不符', ambiguous:'存在多个候选', unmatched:'未匹配',
  outside_schedule:'不在主赛程', missing_batch:'没有实收报价', lab_mismatch:'工作台身份或时点不符',
  invalid_odds:'报价异常', invalid_line:'档位异常', clock_order:'发布时间晚于实收',
  proof_unavailable:'个别报价缺少有效收件凭据，已隔离',
  after_cutoff:'有资料超过可用时限', quote_conflict:'同刻价格冲突', collapsed:'同源重复或旧版已归并',
  line_conflict:'亚洲档位不一致', inversion_failed:'整数让球反解失败', partial_odds:'普通三项有缺列',
  no_remaining_mass:'已知两项未留下有效概率', not_selling:'未在售或隐藏', invalid_had:'普通三项无效', invalid_hhad:'让球三项无效',
}
