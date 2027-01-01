/**
 * AI 推荐服务商（实验设计 / 查验点推荐）。
 *
 * 只有两种接入方式，权限边界不同：
 *   - 本地模型：需要填写接口地址与 API Key；它与「模型 API」共用同一份
 *     OpenAI 兼容配置，保存后视觉判定与 AI 推荐都用这套地址，不会出现两份配置。
 *   - SciencePal：平台地址与 Agent ID 由部署配置固定，本页只允许更新 API Key。
 *
 * 「内置学科规则库」不再作为可选项：它只在模型不可用/结果为空时由后端兜底，
 * 保证教师端永远有一份可改的草稿，但不需要（也不应该）让人手动选择。
 */
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type {
  SciencePalProviderId,
  SciencePalSaveResult,
  SciencePalTestResult,
  SystemStatus,
} from '@/features/admin/system/types'

const PROVIDER_BADGE: Record<string, [string, string]> = {
  sciencepal: ['SciencePal 平台', 'ok'],
  local: ['本地模型', 'info'],
}

const SOURCE_TEXT: Record<string, string> = {
  file: '本页保存（data/sciencepal_api.json）',
  env: '.env 环境变量（旧版接入方式）',
  default: '内置默认（未配置）',
}

/** 页面只认两种服务商；老配置里的 rule 按本地模型显示 */
function asProvider(raw: string): SciencePalProviderId {
  return raw === 'sciencepal' ? 'sciencepal' : 'local'
}

export function SciencePalPanel({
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
  const st = data.sciencepal_api
  const sp = st.config
  const localCfg = data.model_api_config
  const localModels = data.model_api.models ?? []

  const [provider, setProvider] = useState<SciencePalProviderId>(asProvider(sp.provider))
  /** 本地模型：地址 / 模型 / 超时都复用「模型 API」那份配置 */
  const [localUrl, setLocalUrl] = useState(localCfg.base_url)
  const [localModel, setLocalModel] = useState(localCfg.model)
  const [localTimeout, setLocalTimeout] = useState(String(localCfg.timeout))
  const [localKey, setLocalKey] = useState('')
  /** 刚保存过本地模型密钥：等 3 秒轮询回填 api_key_set 之前，别把「必填」判成未填 */
  const [localKeySaved, setLocalKeySaved] = useState(false)
  /** SciencePal：只有密钥可改 */
  const [spKey, setSpKey] = useState('')
  const [dirty, setDirty] = useState(false)
  const [testing, setTesting] = useState(false)
  const [tested, setTested] = useState<SciencePalTestResult | null>(null)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current) return
    setProvider(asProvider(sp.provider))
    setLocalUrl(localCfg.base_url)
    setLocalModel(localCfg.model)
    setLocalTimeout(String(localCfg.timeout))
  }, [sp.provider, localCfg.base_url, localCfg.model, localCfg.timeout])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const localKeyReady = Boolean(localKey.trim() || localCfg.api_key_set || localKeySaved)
  const localComplete = Boolean(localUrl.trim()) && localKeyReady

  const payload = () =>
    provider === 'sciencepal'
      ? { provider, api_key: spKey }
      : {
          provider,
          base_url: localUrl.trim(),
          model: localModel.trim(),
          api_key: localKey,
          timeout: Number(localTimeout) || 60,
        }

  const test = async () => {
    if (provider === 'local' && !localComplete) {
      setToast('请先填写本地模型的接口地址与 API Key')
      return
    }
    setTesting(true)
    try {
      const r = await api.post<SciencePalTestResult>(
        '/api/admin/system/sciencepal-api/test',
        payload(),
      )
      setTested(r)
      setToast(r.message || (r.ok ? '连接成功' : '连接失败'))
    } catch (e) {
      setTested(null)
      setToast(humanize(e))
    } finally {
      setTesting(false)
    }
  }

  const save = async () => {
    if (provider === 'local' && !localComplete) {
      setToast('本地模型需要填写接口地址与 API Key')
      return
    }
    const box: { verify: SciencePalTestResult | null } = { verify: null }
    await act(
      'sciencepalsave',
      async () => {
        const r = await api.put<SciencePalSaveResult>('/api/admin/system/sciencepal-api', payload())
        box.verify = r.verify ?? null
      },
      provider === 'sciencepal'
        ? 'SciencePal 密钥已更新并生效'
        : '本地模型接入已保存并生效（视觉判定与 AI 推荐同步使用）',
    )
    dirtyRef.current = false
    setDirty(false)
    if (provider === 'local' && localKey.trim()) setLocalKeySaved(true)
    setLocalKey('')
    setSpKey('')
    setTested(box.verify)
    if (box.verify && !box.verify.ok) setToast(`已保存；连通性检查未通过：${box.verify.message}`)
  }

  // 表单改动后按表单内容预判，避免「改了但徽标还是旧的」看起来像没保存
  const shownProvider = dirty ? provider : asProvider(st.provider)
  const [badgeText, badgeTone] = PROVIDER_BADGE[shownProvider] ?? ['未配置', 'info']
  const fallback = sp.provider === 'sciencepal' && asProvider(st.provider) !== 'sciencepal'
  const isAgent = provider === 'sciencepal'
  const keySet = isAgent ? sp.api_key_set : localKeyReady

  return (
    <section className="card p-5">
      <PanelTitle title="AI 推荐服务商（实验设计 / 查验点）" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={badgeTone}>{badgeText}</Badge>
        {st.ready === false && !dirty && <Badge tone="warn">缺配置，推荐不可用</Badge>}
        <div className="ml-2 flex gap-2">
          <Button
            variant="ghost"
            size="sm"
            disabled={busy !== null || testing}
            onClick={() => void test()}
          >
            {testing ? '连接中…' : '测试连接'}
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'sciencepalsave' ? '保存中…' : '保存并生效'}
          </Button>
        </div>
      </PanelTitle>

      <p className="mb-3 text-xs text-slate-500">
        教师点「AI 推荐实验设计」时用哪条链路。选本地模型需要填写接口地址与 API Key；
        选 SciencePal 时平台地址与 Agent 由部署固定，只在这里更新密钥。
      </p>

      <div className="mb-3 grid gap-2 md:grid-cols-2">
        {(st.providers ?? []).map((p) => {
          const active = provider === p.id
          return (
            <button
              key={p.id}
              type="button"
              onClick={() => {
                touch()
                setProvider(asProvider(p.id))
              }}
              className={`rounded-md border px-3 py-2 text-left text-xs transition ${
                active
                  ? 'border-brand-500/60 bg-brand-500/10 text-slate-700'
                  : 'border-ink-600 text-slate-600 hover:border-brand-500/30'
              }`}
            >
              <div className="font-medium">{p.name}</div>
              <div className="mt-1 text-[11px] leading-relaxed text-slate-500">{p.note}</div>
            </button>
          )
        })}
      </div>

      {isAgent ? (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <label className="label md:col-span-2">
              平台地址（由部署固定）
              <input
                className="input w-full font-mono text-xs"
                value={sp.base_url || '未配置'}
                readOnly
                disabled
              />
            </label>
            <label className="label">
              Agent ID（由部署固定）
              <input
                className="input w-full font-mono text-xs"
                value={sp.agent_id || '未配置'}
                readOnly
                disabled
              />
            </label>
            <label className="label">
              API Key（可更新）
              <input
                className="input w-full font-mono text-xs"
                type="password"
                autoComplete="off"
                placeholder={sp.api_key_set ? '已设置，留空不修改' : '填写平台 API Key'}
                value={spKey}
                onChange={(e) => {
                  touch()
                  setSpKey(e.target.value)
                }}
              />
            </label>
          </div>
          <p className="mt-2 text-xs text-slate-500">
            平台地址、Agent ID 与模型由部署时的 <code className="font-mono">.env</code> 决定，
            页面不提供修改入口；更换它们需要改部署配置并重启服务。
          </p>
        </>
      ) : (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <label className="label md:col-span-2">
              接口地址
              <input
                className="input w-full font-mono text-xs"
                placeholder="http://127.0.0.1:11434/v1"
                value={localUrl}
                onChange={(e) => {
                  touch()
                  setLocalUrl(e.target.value)
                }}
              />
            </label>
            <label className="label">
              API Key
              <input
                className="input w-full font-mono text-xs"
                type="password"
                autoComplete="off"
                placeholder={localCfg.api_key_set ? '已设置，留空不修改' : '填写 API Key'}
                value={localKey}
                onChange={(e) => {
                  touch()
                  setLocalKey(e.target.value)
                }}
              />
            </label>
            <label className="label">
              模型（可选）
              <input
                className="input w-full font-mono text-xs"
                list="sciencepal-local-model-options"
                placeholder="留空=取接口上报的第一个"
                value={localModel}
                onChange={(e) => {
                  touch()
                  setLocalModel(e.target.value)
                }}
              />
              <datalist id="sciencepal-local-model-options">
                {localModels.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </label>
          </div>

          <details className="mt-3 text-xs text-slate-600">
            <summary className="cursor-pointer select-none">高级</summary>
            <label className="label mt-2">
              单次推理超时（秒）
              <input
                className="input ml-2 w-20 font-mono text-xs"
                inputMode="numeric"
                value={localTimeout}
                onChange={(e) => {
                  touch()
                  setLocalTimeout(e.target.value.replace(/\D/g, '').slice(0, 3))
                }}
              />
            </label>
          </details>

          <p className="mt-2 text-xs text-slate-500">
            本地模型与「模型 API」共用同一份接入配置：这里保存后，视觉判定与 AI 推荐都会使用
            该地址与密钥。
          </p>
          {!localComplete && (
            <p className="mt-1 text-xs text-warn-400">请填写接口地址与 API Key 后再保存</p>
          )}
        </>
      )}

      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="实际生效" v={PROVIDER_BADGE[asProvider(st.provider)]?.[0] ?? st.provider} />
        <Row k="配置来源" v={SOURCE_TEXT[st.source] ?? st.source} />
        <Row k={isAgent ? 'SciencePal 密钥' : '模型 API Key'} v={keySet ? '已设置' : '未设置'} />
        <Row k="配置文件" v={isAgent ? 'data/sciencepal_api.json' : 'data/model_api.json'} />
      </dl>

      {st.message && !dirty && <p className="mt-2 text-xs text-slate-600">{st.message}</p>}

      {tested && (
        <Note tone={tested.ok ? 'ok' : 'warn'} className="mt-3">
          <div className="font-medium">{tested.message}</div>
          {tested.base_url && (
            <div className="mt-1 opacity-80">
              {tested.base_url}
              {tested.latency_ms > 0 ? ` · ${tested.latency_ms} ms` : ''}
            </div>
          )}
          {(tested.models?.length ?? 0) > 0 && (
            <div className="mt-1 opacity-80">可填的模型：{tested.models!.slice(0, 8).join('、')}</div>
          )}
        </Note>
      )}

      {fallback && (
        <Note tone="warn" title="SciencePal 链路未生效，推荐会回落到本地模型" className="mt-3">
          <ul className="mt-1 list-inside list-disc space-y-0.5">
            <li>密钥过期会返回 401：在上面的 API Key 里填新密钥并保存即可，其它配置无需改动</li>
            <li>若提示缺 Agent ID，说明部署配置里没有它，需要改 <code className="font-mono">.env</code> 后重启</li>
            <li>不想用平台：切到「本地模型」，填写接口地址与 API Key</li>
          </ul>
        </Note>
      )}

      {st.source === 'env' && (
        <p className="mt-2 text-xs text-slate-500">
          检测到 <code className="font-mono">.env</code> 里的 SciencePal 配置（旧版接入方式）：
          在这里保存一次后以本页配置为准，之后改密钥不再需要编辑文件或重启服务。
        </p>
      )}
    </section>
  )
}
