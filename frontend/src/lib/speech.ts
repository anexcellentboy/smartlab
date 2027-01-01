/**
 * 告警策略：什么时候该打断学生，什么时候必须闭嘴。
 *
 * 本系统已去掉语音播报，改为「提示音 + 屏幕告警」。音频只剩短提示音，
 * 因此这里的判断决定的是**要不要响**，而文字告警始终上屏（不受此控制）。
 *
 * 规则（产品明确要求）：
 *   1. 只有**判定失败（fail）**与**危险（danger）**才响提示音。
 *   2. pass 一律不响 —— 学生做对时不该被打断。一节课几十个查验点全响一遍，
 *      结果是「本来做对了也被吓得反复确认」，还会盖住真正的告警。
 *   3. unknown / warn（看不清、待确认）不响 —— 这不是错误，只是模型没看准，
 *      用屏幕文字提示即可，不值得每次都打断注意力。
 *   4. 同一帧只响一次：多个 fail 同时到达时不能连珠炮，否则听感是一串噪音。
 *   5. 危险永远响，且优先级最高 —— 这是安全链路，不进上面的合并逻辑。
 *
 * 为什么单独抽成模块：
 *   规则原本散落在「服务端判定」「端侧判定」两处 if 里，改一处漏一处。
 *   集中到这里后，前端只有一处真相，并且可以单测。
 */

/** 需要音频提示的告警等级。 */
export type AlarmLevel = 'danger' | 'fail'

/** 该判定是否需要响提示音（只看单条，未考虑一帧合并）。 */
export function verdictNeedsAlarm(v: string | undefined | null): boolean {
  if (!v) return false
  return v === 'fail' || v === 'danger'
}

/**
 * 综合单条判定与 danger 标记，得出该响哪种音。
 *
 * danger 优先：宁可响最刺耳的那个，也不能把危险降级成普通失败。
 */
export function alarmFor(verdict: string | undefined | null, danger?: boolean): AlarmLevel | null {
  if (danger) return 'danger'
  if (verdict === 'danger') return 'danger'
  if (verdict === 'fail') return 'fail'
  return null
}

/**
 * 从一帧的全部判定中挑出「唯一要响的那一条」。
 *
 * 一帧可能同时返回多个查验点（比如 3 个都不合格）。全响会连成一片，
 * 学生分不清是几个问题；所以只取优先级最高的一个：
 *   有 danger 判定的 → 取它；否则取第一条 fail；全是 pass/unknown → null（静音）。
 */
export function pickAlarmVerdict<T extends { verdict: string; danger?: boolean }>(
  verdicts: T[] | undefined | null,
): T | null {
  if (!verdicts || !verdicts.length) return null
  // 危险优先：先扫一遍有没有 danger，避免「普通 fail 排在前面就响错了音」
  for (const v of verdicts) {
    if (alarmFor(v.verdict, v.danger) === 'danger') return v
  }
  for (const v of verdicts) {
    if (alarmFor(v.verdict, v.danger) === 'fail') return v
  }
  return null
}

/**
 * 服务端排队（`busy` 回包）要不要响提示音。
 *
 * 与规则 2 同理：**好事不出声，坏消息才出声**。busy 有两种来源：
 *   - 真超时/真错误（server_timeout / server_error）：判定没跑出来，学生该知道
 *     「这一帧没人看」，否则他会以为自己被持续检测着，做完直接下一步。
 *   - 排队中：帧只是没轮到，1.5 秒后会自动再传。这时候响等于每秒催一次，
 *     40 人同班时更是全班一起被吵 —— 比不响更糟。
 */
export function busyNeedsAlarm(reason: string | undefined | null): boolean {
  const r = (reason ?? '').trim().toLowerCase()
  return r === 'timeout' || r === 'error' || r === 'server_timeout' || r === 'server_error'
}

/**
 * 告警正文：优先用模型给的 advice，缺失时退回「请检查 X」。
 *
 * 这条文案会直接显示在屏幕上（学生页告警条 / 教师页告警条），
 * 所以必须保证永远有内容 —— 空字符串等于「响了一声但不知道为什么」。
 */
export function alertText(advice: string | undefined | null, name: string): string {
  const a = (advice ?? '').trim()
  return a || `请检查${name}`
}
