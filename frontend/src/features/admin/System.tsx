/**
 * 系统运维（顶级管理员）：页面只做「当前生效概览 + 分组编排」，每块内容各自一个面板。
 *
 * 拆分前这里是一个 519 行的单文件：模型 API 表单、端口表单、防火墙按钮、
 * 目录列表、轮询、toast、busy 全挤在一起，加「语音 API」时已经找不到插入点。
 * 拆完之后又出现过另一个问题：八个面板等权平铺，默认链路和回落链路混在一起，
 * 管理员得逐块读完才知道「现在到底哪个模型在生效」。
 *
 * 现在按「先看清生效链路，再按职责找配置」组织：
 *   0. 当前生效 —— 一眼看到 AI 用哪个模型、服务怎么访问、数据存哪
 *   1. AI 模型与推理 —— 默认 Qwen（底部折叠区合并了通用模型 API 与语音 API）→ SciencePal
 *   2. 可选增强 —— 数字人指导，默认折叠，需先勾选「启用」才展开配置
 *   3. 服务访问 —— 端口 / 防火墙（需手动执行时的命令提示也放在这一组）
 *   4. 数据安全 —— 加密与存储后端
 *
 * 「合并」只针对配置入口：通用模型 API 与语音 API 仍在各自的面板里保存自己的
 * 配置文件与回落链路，后端一行没改。本文件也不碰任何面板的表单状态。
 */
import { useState } from 'react'
import type { ReactNode } from 'react'
import { Badge, Button, ErrorBox, Loading, Note, PageHeader } from '@/components/ui'
import { AudioApiPanel } from '@/features/admin/system/AudioApiPanel'
import { DigitalHumanApiPanel } from '@/features/admin/system/DigitalHumanApiPanel'
import { FirewallPanel } from '@/features/admin/system/FirewallPanel'
import { API_LABEL } from '@/features/admin/system/labels'
import { ModelApiPanel } from '@/features/admin/system/ModelApiPanel'
import { PortPanel } from '@/features/admin/system/PortPanel'
import { QwenPanel } from '@/features/admin/system/QwenPanel'
import { SciencePalPanel } from '@/features/admin/system/SciencePalPanel'
import { StoragePanel } from '@/features/admin/system/StoragePanel'
import type { SystemStatus } from '@/features/admin/system/types'
import { useSystemStatus } from '@/features/admin/system/useSystemStatus'

type Tone = 'ok' | 'warn' | 'danger' | 'info'

const SECTIONS = [
  { id: 'sys-ai', index: '01', label: 'AI 模型与推理' },
  { id: 'sys-extras', index: '02', label: '可选增强' },
  { id: 'sys-network', index: '03', label: '服务访问' },
  { id: 'sys-data', index: '04', label: '数据安全' },
]

type OverviewRow = { label: string; value: string; note?: string; tone?: Tone }

/** 顶部概览：把「配置了很多处」收敛成「当前到底生效的是哪条链路」。 */
function Overview({ data }: { data: SystemStatus }) {
  const q = data.qwen_api
  const model = data.model_api
  const [modelLabel, modelTone] = API_LABEL[model.state] ?? [model.state, 'info']
  const audioServer =
    data.audio_api.asr_mode === 'server' || data.audio_api.tts_mode === 'server'
  const dh = data.digital_human_api
  const recommendFallback =
    data.sciencepal_api.provider === 'sciencepal' ? 'SciencePal' : '本地模型'

  const rows: OverviewRow[] = [
    {
      label: '推理模式',
      value: data.infer_mode,
      note: data.infer_mode === 'mock' ? '演示模式' : '正常',
      tone: data.infer_mode === 'mock' ? 'warn' : 'ok',
    },
    {
      label: 'AI 实时查验',
      value: q.realtime_ready
        ? `${q.realtime_model} · ${q.config.realtime_transport === 'realtime_ws' ? 'Realtime' : 'SSE'}`
        : '回落：通用模型 API',
      note: q.realtime_ready ? 'Qwen 默认链路' : 'Qwen 未启用',
      tone: q.realtime_ready ? 'ok' : 'warn',
    },
    {
      label: 'AI 推荐查验点',
      value: q.recommend_ready ? q.recommend_model : `回落：${recommendFallback}`,
      note: q.recommend_ready ? 'Qwen 默认链路' : 'Qwen 未启用',
      tone: q.recommend_ready ? 'ok' : 'warn',
    },
    {
      label: '通用模型 API',
      value: model.model || '未设置',
      note: modelLabel,
      tone: modelTone,
    },
    {
      label: '语音 / 数字人',
      value: `${audioServer ? '服务端' : '浏览器内置'} / ${
        !dh ? '内置形象' : !dh.config.enabled ? '未启用' : dh.provider === 'external' ? '外部服务' : '内置形象'
      }`,
    },
    {
      label: '服务访问',
      value: `${data.port.current.port} · ${data.port.settings.scope === 'lan' ? '局域网' : '仅本机'}`,
      note: data.port.firewall.exists ? '已放行' : '未放行',
      tone: data.port.firewall.exists ? 'ok' : 'warn',
    },
    {
      label: '数据存储',
      value:
        data.storage.effective === 's3'
          ? `${data.storage.backend} · ${data.storage.bucket || '对象存储'}`
          : '本机 data/media',
      note: data.encryption.available ? '已加密' : '未加密',
      tone: data.encryption.available ? 'ok' : 'warn',
    },
  ]

  return (
    <div className="card p-4">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="section-title">当前生效</h2>
        <span className="text-xs text-slate-500">配置保存即生效，无需重启服务</span>
      </div>
      <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2 lg:grid-cols-4">
        {rows.map((r) => (
          <div key={r.label} className="min-w-0">
            <dt className="text-xs text-slate-500">{r.label}</dt>
            <dd className="mt-1 flex flex-wrap items-center gap-1.5">
              <span className="truncate text-sm text-slate-700" title={r.value}>
                {r.value}
              </span>
              {r.note && r.tone && <Badge tone={r.tone}>{r.note}</Badge>}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

/** 分组快速跳转：不写入 URL hash，避免和路由冲突。 */
function SectionNav() {
  return (
    <nav className="flex flex-wrap gap-2" aria-label="系统运维分组导航">
      {SECTIONS.map((s) => (
        <button
          key={s.id}
          type="button"
          className="rounded-md border border-ink-600 px-2.5 py-1 text-xs text-slate-600 hover:border-brand-500 hover:text-brand-400"
          onClick={() =>
            document.getElementById(s.id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
          }
        >
          <span className="mr-1 font-mono text-brand-400">{s.index}</span>
          {s.label}
        </button>
      ))}
    </nav>
  )
}

function Section({
  id,
  index,
  title,
  desc,
  children,
}: {
  id: string
  index: string
  title: string
  desc: string
  children: ReactNode
}) {
  return (
    <section id={id} className="scroll-mt-4">
      <div className="mb-3 flex flex-wrap items-baseline gap-x-2 gap-y-1 border-b border-ink-600 pb-2">
        <span className="font-mono text-xs text-brand-400">{index}</span>
        <h2 className="text-sm font-medium text-slate-700">{title}</h2>
        <span className="text-xs text-slate-500">{desc}</span>
      </div>
      <div className="space-y-3">{children}</div>
    </section>
  )
}

/** 面板前的一行说明：把「默认 / 回落」这类优先级显式标出来。 */
function PanelHint({ step, text, tone }: { step: string; text: string; tone: Tone }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <Badge tone={tone}>{step}</Badge>
      <span className="text-slate-500">{text}</span>
    </div>
  )
}

type PanelProps = {
  data: SystemStatus
  busy: string | null
  act: (key: string, fn: () => Promise<unknown>, okText: string) => Promise<void>
  setToast: (text: string | null) => void
}

/**
 * 数字人改为可选项：默认收起，勾选「启用数字人指导」才展开完整配置。
 * 开关只控制这一页是否展示配置，不直接改后端 enabled —— 真正的启用/关闭仍由
 * 面板自己的开关 +「保存并生效」决定，避免外层勾选与面板内未保存编辑互相覆盖。
 */
function DigitalHumanOptional(props: PanelProps) {
  const [expanded, setExpanded] = useState(false)
  const status = props.data.digital_human_api
  const enabledNow = status?.spec.enabled ?? false

  return (
    <div className="space-y-3">
      <div className="card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex items-center gap-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={expanded}
              onChange={(e) => setExpanded(e.target.checked)}
            />
            <span>启用数字人指导（可选）</span>
          </label>
          <Badge tone={enabledNow ? 'ok' : 'warn'}>
            {enabledNow ? '服务端当前已启用' : '服务端当前已关闭'}
          </Badge>
        </div>
        <p className="mt-2 text-xs text-slate-500">
          默认收起配置。数字人指导是可选能力，勾选后展开下方配置，用面板内的启用开关调整并保存才会写回服务端；
          取消勾选只收起本页配置，不会改动已保存的设置，也不影响 AI 查验与语音问答。
        </p>
      </div>
      {expanded && status && <DigitalHumanApiPanel {...props} />}
      {expanded && !status && (
        <Note tone="warn">当前服务端未下发数字人配置（老版本后端），无法展开配置。</Note>
      )}
    </div>
  )
}

export default function AdminSystem() {
  const { data, err, toast, setToast, busy, manual, load, act } = useSystemStatus()

  if (!data) {
    return err ? <ErrorBox message={err} onRetry={() => void load()} /> : <Loading text="读取服务状态…" />
  }

  const qwenOn = data.qwen_api.realtime_ready || data.qwen_api.recommend_ready

  return (
    <div className="space-y-6">
      <PageHeader
        title="系统运维"
        desc={
          <>
            按「当前生效 → AI 模型 → 可选能力 → 服务访问 → 数据安全」分组；
            通用模型 API 与语音 API 已并入 Qwen 面板；当前推理模式：
            <span className="font-medium text-brand-400"> {data.infer_mode}</span>
          </>
        }
        actions={
          <Button variant="ghost" size="sm" onClick={() => void load()}>
            刷新
          </Button>
        }
      />

      {err && <ErrorBox message={err} onRetry={() => void load()} />}
      {toast && <Note tone="brand">{toast}</Note>}

      <Overview data={data} />
      <SectionNav />

      <Section
        id="sys-ai"
        index="01"
        title="AI 模型与推理"
        desc="默认 Qwen；通用模型 API 与语音 API 收在其底部折叠区，SciencePal 单独配置"
      >
        <PanelHint
          step="默认"
          tone={qwenOn ? 'ok' : 'warn'}
          text="Qwen 专用模型：实时查验与推荐查验点各用一款模型，填了百炼 API Key 即生效"
        />
        <QwenPanel
          data={data}
          busy={busy}
          act={act}
          setToast={setToast}
          fallback={
            <>
              <PanelHint
                step="回落 1"
                tone="info"
                text="通用模型 API：Qwen 未启用或调用失败时，实时判定 / 问 AI / 复盘走这里"
              />
              <ModelApiPanel data={data} busy={busy} act={act} setToast={setToast} />
              <PanelHint
                step="语音"
                tone="info"
                text="语音 API：学生端语音识别与朗读；不配置则走浏览器内置能力"
              />
              <AudioApiPanel data={data} busy={busy} act={act} setToast={setToast} />
            </>
          }
        />
        <PanelHint
          step="回落 2"
          tone="info"
          text="AI 推荐服务商：推荐查验点的 SciencePal / 本地模型链路"
        />
        <SciencePalPanel data={data} busy={busy} act={act} setToast={setToast} />
      </Section>

      <Section
        id="sys-extras"
        index="02"
        title="可选增强"
        desc="数字人指导为可选能力，默认折叠，勾选后展开配置"
      >
        <DigitalHumanOptional data={data} busy={busy} act={act} setToast={setToast} />
      </Section>

      <Section
        id="sys-network"
        index="03"
        title="服务访问"
        desc="学生端能否连进来，取决于端口范围与防火墙"
      >
        {manual && (
          <Note tone="warn" title="也可以管理员身份打开命令提示符执行（复制即用）：">
            <code className="mt-1 block select-all break-all rounded-sm bg-ink-700 p-2 font-mono text-xs text-slate-700">
              {manual}
            </code>
          </Note>
        )}
        <div className="grid gap-4 lg:grid-cols-2">
          <PortPanel data={data} busy={busy} act={act} />
          <FirewallPanel data={data} busy={busy} act={act} />
        </div>
      </Section>

      <Section
        id="sys-data"
        index="04"
        title="数据安全"
        desc="密钥来源与实验附件的存储后端"
      >
        <StoragePanel data={data} busy={busy} act={act} setToast={setToast} />
      </Section>
    </div>
  )
}
