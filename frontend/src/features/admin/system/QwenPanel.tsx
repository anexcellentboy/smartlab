/**
 * Qwen 专用模型（系统默认项）：AI 实时查验与 AI 推荐查验点各用各的模型。
 *
 * 为什么单独一份配置：通用模型 API 被实时判定、问 AI、复盘、记录表识别共用，
 * 而 SciencePal 的「本地模型」分支还会把地址写回那份配置；把 Qwen 模型名直接
 * 塞进去，改推荐模型就会连带换掉画面判定的模型。这里用 `data/qwen_api.json`
 * 把两条链路彻底分开，任一条没配好只回落自己的原有链路。
 *
 * 没有 API Key 时两条链路都不启用（内置模型名照样显示，填完 Key 即生效），
 * 因此老部署升级后行为完全不变。
 */
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Field, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type {
  QwenAPIConfig,
  QwenAPITestResult,
  QwenRealtimeTransport,
  SystemStatus,
} from '@/features/admin/system/types'

type Form = {
  enabled: boolean
  baseUrl: string
  apiKey: string
  transport: QwenRealtimeTransport
  realtimeModel: string
  wsUrl: string
  rtTimeout: string
  rtMaxTokens: string
  rtTemp: string
  reuseSession: boolean
  stripThinking: boolean
  sessionIdle: string
  maxSessions: string
  turnTimeout: string
  frameInterval: string
  jpegQuality: string
  maxFrameEdge: string
  recModel: string
  recTimeout: string
  recMaxTokens: string
  recTemp: string
  recThinking: boolean
  recJson: boolean
}

const toForm = (cfg: QwenAPIConfig): Form => ({
  enabled: cfg.enabled,
  baseUrl: cfg.base_url,
  apiKey: '',
  transport: cfg.realtime_transport,
  realtimeModel: cfg.realtime_model,
  wsUrl: cfg.realtime_ws_url,
  rtTimeout: String(cfg.realtime_timeout),
  rtMaxTokens: String(cfg.realtime_max_tokens),
  rtTemp: String(cfg.realtime_temperature),
  reuseSession: cfg.realtime_reuse_session,
  stripThinking: cfg.realtime_strip_thinking,
  sessionIdle: String(cfg.realtime_session_idle_s),
  maxSessions: String(cfg.realtime_max_sessions),
  turnTimeout: String(cfg.realtime_turn_timeout),
  frameInterval: String(cfg.realtime_frame_interval_ms),
  jpegQuality: String(cfg.realtime_jpeg_quality),
  maxFrameEdge: String(cfg.realtime_max_frame_edge),
  recModel: cfg.recommend_model,
  recTimeout: String(cfg.recommend_timeout),
  recMaxTokens: String(cfg.recommend_max_tokens),
  recTemp: String(cfg.recommend_temperature),
  recThinking: cfg.recommend_enable_thinking,
  recJson: cfg.recommend_json_mode,
})

export function QwenPanel({
  data,
  busy,
  act,
  setToast,
  fallback,
}: {
  data: SystemStatus
  busy: string | null
  act: (key: string, fn: () => Promise<unknown>, okText: string) => Promise<void>
  setToast: (text: string | null) => void
  /** 回落链路（通用模型 API / 语音 API）：收在面板底部的折叠区 */
  fallback?: React.ReactNode
}) {
  const st = data.qwen_api
  const cfg = st.config
  const d = st.defaults

  const [form, setForm] = useState<Form>(toForm(cfg))
  const [tested, setTested] = useState<QwenAPITestResult | null>(null)
  const [dirty, setDirty] = useState(false)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current) return
    setForm(toForm(cfg))
  }, [cfg])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    touch()
    setForm((f) => ({ ...f, [key]: value }))
  }

  /** 数字输入：空值/非法回落到当前配置；temperature 允许 0（确定性输出） */
  const num = (raw: string, fallback: number, allowZero = false) => {
    const n = Number(raw)
    if (!Number.isFinite(n)) return fallback
    return allowZero ? Math.max(0, n) : (n > 0 ? n : fallback)
  }

  const payload = () => ({
    enabled: form.enabled,
    base_url: form.baseUrl.trim(),
    api_key: form.apiKey,
    realtime_model: form.realtimeModel.trim(),
    realtime_transport: form.transport,
    realtime_ws_url: form.wsUrl.trim(),
    realtime_timeout: num(form.rtTimeout, cfg.realtime_timeout),
    realtime_max_tokens: num(form.rtMaxTokens, cfg.realtime_max_tokens),
    realtime_temperature: num(form.rtTemp, cfg.realtime_temperature, true),
    realtime_reuse_session: form.reuseSession,
    realtime_strip_thinking: form.stripThinking,
    realtime_session_idle_s: num(form.sessionIdle, cfg.realtime_session_idle_s),
    realtime_max_sessions: num(form.maxSessions, cfg.realtime_max_sessions),
    realtime_turn_timeout: num(form.turnTimeout, cfg.realtime_turn_timeout),
    realtime_frame_interval_ms: num(form.frameInterval, cfg.realtime_frame_interval_ms),
    realtime_jpeg_quality: num(form.jpegQuality, cfg.realtime_jpeg_quality),
    realtime_max_frame_edge: num(form.maxFrameEdge, cfg.realtime_max_frame_edge),
    recommend_model: form.recModel.trim(),
    recommend_timeout: num(form.recTimeout, cfg.recommend_timeout),
    recommend_max_tokens: num(form.recMaxTokens, cfg.recommend_max_tokens),
    recommend_temperature: num(form.recTemp, cfg.recommend_temperature, true),
    recommend_enable_thinking: form.recThinking,
    recommend_json_mode: form.recJson,
  })

  const save = async () => {
    await act(
      'qwensave',
      () => api.put('/api/admin/system/qwen-api', payload()),
      'Qwen 专用模型已保存并生效（两条链路各自独立）',
    )
    dirtyRef.current = false
    setDirty(false)
    setForm((f) => ({ ...f, apiKey: '' }))
  }

  const test = async () => {
    try {
      const r = await api.post<QwenAPITestResult>('/api/admin/system/qwen-api/test', payload())
      setTested(r)
    } catch (e) {
      setToast(humanize(e))
    }
  }

  const restoreDefaults = () => {
    touch()
    setForm((f) => ({
      ...f,
      baseUrl: d.base_url,
      transport: d.realtime_transport,
      realtimeModel: d.realtime_model,
      wsUrl: d.realtime_ws_url,
      frameInterval: String(d.realtime_frame_interval_ms),
      jpegQuality: String(d.realtime_jpeg_quality),
      maxFrameEdge: String(d.realtime_max_frame_edge),
      recModel: d.recommend_model,
    }))
  }

  const probeText = tested
    ? `${tested.ok ? '已连接' : '未连通'}${(tested.models ?? []).length
      ? ` · ${(tested.models ?? []).length} 个模型` : ''}`
    : cfg.api_key_set ? '已配置 Key' : '未配置 Key'

  return (
    <section className="card p-5">
      <PanelTitle title="Qwen 专用模型（系统默认项）" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={st.realtime_ready ? 'ok' : 'warn'}>
          实时查验：{st.realtime_ready ? '已启用' : '回落'}
        </Badge>
        <Badge tone={st.recommend_ready ? 'ok' : 'warn'}>
          推荐查验点：{st.recommend_ready ? '已启用' : '回落'}
        </Badge>
        <div className="ml-2 flex flex-wrap gap-2">
          <Button variant="ghost" size="sm" disabled={busy !== null} onClick={restoreDefaults}>
            恢复默认
          </Button>
          <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void test()}>
            测试连接
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'qwensave' ? '保存并校验中…' : '保存并生效'}
          </Button>
        </div>
      </PanelTitle>

      <p className="mb-3 text-xs text-slate-500">
        两个 AI 功能各绑一款模型：实时查验用 <code className="font-mono">{d.realtime_model}</code>，
        推荐查验点用 <code className="font-mono">{d.recommend_model}</code>。
        没有 API Key 时两条链路都不启用，实时查验回落通用模型 API、推荐回落 SciencePal / 本地模型。
      </p>

      <div className="grid gap-3 md:grid-cols-3">
        <Field label="百炼接口地址" className="md:col-span-2">
          <input className="input w-full font-mono text-xs" value={form.baseUrl}
            placeholder={d.base_url} onChange={(e) => set('baseUrl', e.target.value)} />
        </Field>
        <Field label="API Key"
          hint={cfg.api_key_set ? '已设置；留空表示不修改' : '填了 Key 才启用专用链路'}>
          <input className="input w-full font-mono text-xs" type="password" autoComplete="off"
            value={form.apiKey} placeholder={cfg.api_key_set ? '已设置，留空不修改' : '百炼 API Key'}
            onChange={(e) => set('apiKey', e.target.value)} />
        </Field>
        <Field label="实时查验传输方式" className="md:col-span-3" hint={
          st.transports.find((t) => t.id === form.transport)?.note
        }>
          <div className="flex flex-wrap gap-2">
            {st.transports.map((t) => (
              <label key={t.id} className="flex items-center gap-1.5 text-xs text-slate-700">
                <input type="radio" name="qwen-transport" checked={form.transport === t.id}
                  onChange={() => set('transport', t.id)} />
                {t.name}
              </label>
            ))}
          </div>
        </Field>
      </div>

      <label className="my-3 flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={form.enabled}
          onChange={(e) => set('enabled', e.target.checked)} />
        启用 Qwen 专用链路（关掉后两个功能都走原有链路）
      </label>

      <div className="grid gap-3 md:grid-cols-2">
        <div className="rounded-sm border border-ink-600 p-3">
          <h3 className="mb-2 text-xs font-medium text-slate-700">AI 实时查验</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="专用模型" className="sm:col-span-2">
              <input className="input w-full font-mono text-xs" value={form.realtimeModel}
                placeholder={d.realtime_model}
                onChange={(e) => set('realtimeModel', e.target.value)} />
            </Field>
            <Field label="Realtime 地址">
              <input className="input w-full font-mono text-xs" value={form.wsUrl}
                placeholder={d.realtime_ws_url} onChange={(e) => set('wsUrl', e.target.value)} />
            </Field>
            <Field label="单轮超时（秒）">
              <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.rtTimeout}
                onChange={(e) => set('rtTimeout', e.target.value.replace(/[^\d.]/g, ''))} />
            </Field>
            <Field label="max_tokens">
              <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.rtMaxTokens}
                onChange={(e) => set('rtMaxTokens', e.target.value.replace(/\D/g, ''))} />
            </Field>
            <Field label="temperature">
              <input className="input w-full font-mono text-xs" inputMode="decimal" value={form.rtTemp}
                onChange={(e) => set('rtTemp', e.target.value.replace(/[^\d.]/g, ''))} />
            </Field>
          </div>
          <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-700">
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.reuseSession}
                onChange={(e) => set('reuseSession', e.target.checked)} />
              按课堂+学生复用会话
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.stripThinking}
                onChange={(e) => set('stripThinking', e.target.checked)} />
              解析前剥掉思考过程
            </label>
          </div>
        </div>

        <div className="rounded-sm border border-ink-600 p-3">
          <h3 className="mb-2 text-xs font-medium text-slate-700">AI 推荐查验点</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="专用模型" className="sm:col-span-2">
              <input className="input w-full font-mono text-xs" value={form.recModel}
                placeholder={d.recommend_model}
                onChange={(e) => set('recModel', e.target.value)} />
            </Field>
            <Field label="超时（秒）">
              <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.recTimeout}
                onChange={(e) => set('recTimeout', e.target.value.replace(/[^\d.]/g, ''))} />
            </Field>
            <Field label="max_tokens">
              <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.recMaxTokens}
                onChange={(e) => set('recMaxTokens', e.target.value.replace(/\D/g, ''))} />
            </Field>
            <Field label="temperature">
              <input className="input w-full font-mono text-xs" inputMode="decimal" value={form.recTemp}
                onChange={(e) => set('recTemp', e.target.value.replace(/[^\d.]/g, ''))} />
            </Field>
          </div>
          <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-700">
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.recThinking}
                onChange={(e) => set('recThinking', e.target.checked)} />
              启用混合思考
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.recJson}
                onChange={(e) => set('recJson', e.target.checked)} />
              强制 JSON 输出
            </label>
          </div>
        </div>
      </div>

      <details className="mt-3 text-xs text-slate-600">
        <summary className="cursor-pointer select-none">高级：采集参数与 Realtime 会话</summary>
        <div className="mt-2 grid gap-3 md:grid-cols-4">
          <Field label="抽帧间隔（ms）">
            <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.frameInterval}
              onChange={(e) => set('frameInterval', e.target.value.replace(/\D/g, ''))} />
          </Field>
          <Field label="JPEG 质量（0.1-1.0）">
            <input className="input w-full font-mono text-xs" inputMode="decimal" value={form.jpegQuality}
              onChange={(e) => set('jpegQuality', e.target.value.replace(/[^\d.]/g, ''))} />
          </Field>
          <Field label="画面长边（px）">
            <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.maxFrameEdge}
              onChange={(e) => set('maxFrameEdge', e.target.value.replace(/\D/g, ''))} />
          </Field>
          <Field label="会话空闲回收（秒）">
            <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.sessionIdle}
              onChange={(e) => set('sessionIdle', e.target.value.replace(/\D/g, ''))} />
          </Field>
          <Field label="最大会话数">
            <input className="input w-full font-mono text-xs" inputMode="numeric" value={form.maxSessions}
              onChange={(e) => set('maxSessions', e.target.value.replace(/\D/g, ''))} />
          </Field>
        </div>
      </details>

      {tested && (
        <Note tone={tested.ok ? 'ok' : 'warn'} className="mt-3">
          {tested.message}
          {tested.ws_dependency === false ? '（缺少 websocket-client，实时查验会回落 SSE）' : ''}
        </Note>
      )}

      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="实时查验链路" v={st.realtime_ready ? `${st.realtime_model} · ${
          form.transport === 'realtime_ws' ? 'Realtime' : 'SSE'}` : '未启用（回落通用模型）'} />
        <Row k="推荐链路" v={st.recommend_ready ? st.recommend_model : '未启用（回落 SciencePal / 本地）'} />
        <Row k="探测结果" v={probeText} />
        <Row k="配置文件" v="data/qwen_api.json" />
      </dl>

      {fallback && (
        <details className="mt-4 border-t border-ink-600 pt-3">
          <summary className="cursor-pointer select-none text-xs text-slate-600">
            回落链路：通用模型 API 与语音 API
          </summary>
          <div className="mt-3 space-y-3">{fallback}</div>
        </details>
      )}
    </section>
  )
}
