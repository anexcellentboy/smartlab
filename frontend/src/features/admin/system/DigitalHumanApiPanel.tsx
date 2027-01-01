/**
 * 数字人指导（可选）：形象来源、话术模型与自动指导开关。
 *
 * 与后端 launcher/digitalhumanapi.py 一一对应：
 *   - builtin（默认）：学生端内置 SVG 形象，话术复用「模型 API」、朗读复用「语音 API」，零新增服务；
 *   - external：话术仍由本系统生成，形象与音视频交给第三方渲染服务；
 *   - 关掉总开关 = 学生控制台完全不出现数字人面板，其余实验流程不受影响。
 */
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Note } from '@/components/ui'
import { api } from '@/lib/api'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type {
  DigitalHumanSaveResult,
  DigitalHumanStatus,
  DigitalHumanTestResult,
  SystemStatus,
} from '@/features/admin/system/types'

export function DigitalHumanApiPanel({
  data,
  busy,
  act,
  setToast,
}: {
  data: SystemStatus
  busy: string | null
  act: (key: string, fn: () => Promise<unknown>, okText: string) => Promise<void>
  setToast: (text: string | null) => void
}) {
  const status: DigitalHumanStatus | undefined = data.digital_human_api
  const cfg = status?.config
  const [enabled, setEnabled] = useState(cfg?.enabled ?? true)
  const [name, setName] = useState(cfg?.name ?? '小钢炮')
  const [avatar, setAvatar] = useState(cfg?.avatar ?? 'teacher')
  const [provider, setProvider] = useState(cfg?.provider ?? 'builtin')
  const [baseUrl, setBaseUrl] = useState(cfg?.base_url ?? '')
  const [apiKey, setApiKey] = useState('')
  const [avatarId, setAvatarId] = useState(cfg?.avatar_id ?? '')
  const [renderPath, setRenderPath] = useState(cfg?.render_path ?? '/v1/digital-human/render')
  const [guideModel, setGuideModel] = useState(cfg?.guide_model ?? '')
  const [proactive, setProactive] = useState(cfg?.proactive ?? true)
  const [speak, setSpeak] = useState(cfg?.speak ?? true)
  const [timeout, setTimeoutSec] = useState(String(cfg?.timeout ?? 20))
  const [dirty, setDirty] = useState(false)
  const [tested, setTested] = useState<DigitalHumanTestResult | null>(null)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current || !cfg) return
    setEnabled(cfg.enabled)
    setName(cfg.name)
    setAvatar(cfg.avatar)
    setProvider(cfg.provider)
    setBaseUrl(cfg.base_url)
    setAvatarId(cfg.avatar_id)
    setRenderPath(cfg.render_path)
    setGuideModel(cfg.guide_model)
    setProactive(cfg.proactive)
    setSpeak(cfg.speak)
    setTimeoutSec(String(cfg.timeout))
  }, [cfg?.enabled, cfg?.name, cfg?.avatar, cfg?.provider, cfg?.base_url, cfg?.avatar_id,
    cfg?.render_path, cfg?.guide_model, cfg?.proactive, cfg?.speak, cfg?.timeout, cfg])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const payload = () => ({
    enabled,
    name: name.trim() || '小钢炮',
    avatar,
    provider,
    base_url: baseUrl.trim(),
    api_key: apiKey,
    avatar_id: avatarId.trim(),
    render_path: renderPath.trim() || '/v1/digital-human/render',
    guide_model: guideModel.trim(),
    proactive,
    speak,
    timeout: Number(timeout) || 20,
  })

  const save = async () => {
    const box: { verify: DigitalHumanTestResult | null } = { verify: null }
    await act(
      'dhsave',
      async () => {
        const r = await api.put<DigitalHumanSaveResult>('/api/admin/system/digital-human-api', payload())
        box.verify = r.verify ?? null
      },
      '数字人配置已保存并生效（学生端刷新页面即可）',
    )
    dirtyRef.current = false
    setDirty(false)
    setApiKey('')
    setTested(box.verify)
    if (box.verify && !box.verify.ok) setToast(`已保存；连通性检查未通过：${box.verify.message}`)
  }

  const test = async () => {
    try {
      const r = await api.post<DigitalHumanTestResult>(
        '/api/admin/system/digital-human-api/test', payload(),
      )
      setTested(r)
    } catch {
      // act 的 toast 已经够清楚；这里只保留上一次结果，不覆盖成空白
    }
  }

  const external = provider === 'external'
  const tone = !enabled ? 'warn' : !status?.ready ? 'warn' : external ? 'ok' : 'info'
  const badge = !enabled ? '已关闭' : external ? '外部渲染服务' : '内置形象（零依赖）'

  return (
    <section className="card p-5">
      <PanelTitle title="数字人指导（可选）" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={tone}>{badge}</Badge>
        <div className="ml-2 flex gap-2">
          <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void test()}>
            测试连接
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'dhsave' ? '保存并校验中…' : '保存并生效'}
          </Button>
        </div>
      </PanelTitle>

      <label className="mb-3 flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={enabled} onChange={(e) => { touch(); setEnabled(e.target.checked) }} />
        在学生实验控制台启用数字人指导
        <span className="text-slate-500">关闭后只保留原有 AI 查验与语音问答</span>
      </label>

      <p className="mb-3 text-xs text-slate-500">
        默认「内置形象」：形象与口型由浏览器渲染，讲解话术复用模型 API，朗读复用语音 API / 浏览器，
        不需要任何额外服务。已有数字人平台时选「外部渲染服务」，本系统仍负责结合实验步骤、
        查验点与危险红线生成话术，再把文字与情绪交给平台合成音视频。
      </p>

      <div className="grid gap-3 md:grid-cols-4">
        <label className="label">
          数字人称呼
          <input className="input w-full text-xs" value={name} maxLength={24} disabled={!enabled}
            onChange={(e) => { touch(); setName(e.target.value) }} />
        </label>
        <label className="label">
          形象来源
          <select className="input w-full text-xs" value={provider} disabled={!enabled}
            onChange={(e) => { touch(); setProvider(e.target.value) }}>
            {(status?.providers ?? [{ id: 'builtin', name: '内置形象', note: '' },
              { id: 'external', name: '外部数字人服务', note: '' }]).map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
        </label>
        <label className="label">
          内置形象（外部渲染失败时兜底）
          <select className="input w-full text-xs" value={avatar} disabled={!enabled}
            onChange={(e) => { touch(); setAvatar(e.target.value) }}>
            {(status?.avatar_presets ?? [{ id: 'teacher', name: '实验指导教师', note: '' },
              { id: 'robot', name: '实验室机器人', note: '' }]).map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
        </label>
        <label className="label">
          话术模型
          <input className="input w-full font-mono text-xs" placeholder="留空 = 复用模型 API"
            value={guideModel} disabled={!enabled}
            onChange={(e) => { touch(); setGuideModel(e.target.value) }} />
        </label>
      </div>

      <div className="mt-3 flex flex-wrap gap-4">
        <label className="flex items-center gap-2 text-xs text-slate-700">
          <input type="checkbox" checked={proactive} disabled={!enabled}
            onChange={(e) => { touch(); setProactive(e.target.checked) }} />
          查验失败 / 危险时自动讲解
        </label>
        <label className="flex items-center gap-2 text-xs text-slate-700">
          <input type="checkbox" checked={speak} disabled={!enabled}
            onChange={(e) => { touch(); setSpeak(e.target.checked) }} />
          讲解时朗读（关闭则只显示字幕）
        </label>
      </div>

      {external && (
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <label className="label md:col-span-2">
            数字人服务根地址
            <input className="input w-full font-mono text-xs" placeholder="http://127.0.0.1:9000"
              value={baseUrl} disabled={!enabled}
              onChange={(e) => { touch(); setBaseUrl(e.target.value) }} />
          </label>
          <label className="label">
            平台形象 ID
            <input className="input w-full font-mono text-xs" placeholder="可留空，用平台默认形象"
              value={avatarId} disabled={!enabled}
              onChange={(e) => { touch(); setAvatarId(e.target.value) }} />
          </label>
          <label className="label">
            API Key
            <input className="input w-full font-mono text-xs" type="password" autoComplete="off"
              placeholder={cfg?.api_key_set ? '已设置，留空不修改' : '不需要鉴权可留空'}
              value={apiKey} disabled={!enabled}
              onChange={(e) => { touch(); setApiKey(e.target.value) }} />
          </label>
          <label className="label md:col-span-2">
            渲染接口路径
            <input className="input w-full font-mono text-xs" placeholder="/v1/digital-human/render"
              value={renderPath} disabled={!enabled}
              onChange={(e) => { touch(); setRenderPath(e.target.value) }} />
          </label>
        </div>
      )}

      <details className="mt-3 text-xs text-slate-600">
        <summary className="cursor-pointer select-none">高级</summary>
        <label className="label mt-2">
          话术 / 渲染超时（秒）
          <input className="input ml-2 w-20 font-mono text-xs" inputMode="numeric" value={timeout}
            disabled={!enabled}
            onChange={(e) => { touch(); setTimeoutSec(e.target.value.replace(/\D/g, '').slice(0, 3)) }} />
        </label>
        <p className="mt-2 text-slate-500">
          外部服务契约：POST {'{base_url}'}{renderPath || '/v1/digital-human/render'}，
          请求 {'{text, cue, emotion, gesture, avatar_id, session_id, student_id}'}，
          响应 {'{video_url?, audio_url?, visemes?: [{t, v}]}'}；
          健康检查为 GET /v1/digital-human/health。任一失败都会自动回落到内置形象。
        </p>
      </details>

      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="生效链路" v={status?.message ?? '—'} />
        <Row k="实际地址" v={external ? baseUrl.trim() || '—' : status?.base_url || '浏览器 + 模型 API'} />
        <Row k="自动指导" v={proactive ? '开启' : '关闭'} />
        <Row k="配置文件" v="data/digital_human_api.json" />
      </dl>

      {tested && (
        <Note tone={tested.ok ? 'ok' : 'warn'} className="mt-3">{tested.message}</Note>
      )}
      {!enabled && (
        <p className="mt-2 text-xs text-warn-500">数字人指导已关闭：学生控制台不显示该面板。</p>
      )}
    </section>
  )
}
