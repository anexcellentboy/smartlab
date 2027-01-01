/**
 * 模型 API 接入（本地 / 云端）：一个 OpenAI 兼容服务的地址、模型、密钥与超时。
 *
 * 系统不托管推理进程，只保存接入信息并探测通不通：
 *   - 地址：本机 Ollama / LM Studio / llama.cpp server，或任意云端的 `/v1`；
 *   - 模型：留空 = 取接口 `/v1/models` 上报的第一个；
 *   - 密钥：本机服务多数不需要，云端必填；只回报「是否已设置」，绝不回显明文。
 *
 * 保存即写 `data/model_api.json` 并立即生效；SciencePal 面板的「本地模型」分支
 * 也写这份配置，两者共用同一套地址，不会出现两份互相打架的接入。
 */
import { useEffect, useId, useRef, useState } from 'react'
import { Badge, Button, Field, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { API_LABEL } from '@/features/admin/system/labels'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type { ModelAPIStatus, SystemStatus } from '@/features/admin/system/types'

export function ModelApiPanel({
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
  const cfg = data.model_api_config
  const [baseUrl, setBaseUrl] = useState(cfg.base_url)
  const [model, setModel] = useState(cfg.model)
  const [apiKey, setApiKey] = useState('')
  const [timeout, setTimeoutSec] = useState(String(cfg.timeout))
  const [tested, setTested] = useState<ModelAPIStatus | null>(null)
  const [dirty, setDirty] = useState(false)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current) return
    setBaseUrl(cfg.base_url)
    setModel(cfg.model)
    setTimeoutSec(String(cfg.timeout))
  }, [cfg.base_url, cfg.model, cfg.timeout])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const payload = () => ({
    base_url: baseUrl.trim(),
    model: model.trim(),
    api_key: apiKey,
    timeout: Number(timeout) || 60,
  })

  const save = async () => {
    await act(
      'modelsave',
      () => api.put('/api/admin/system/model-api', payload()),
      '模型接入已保存并生效（无需重启）',
    )
    dirtyRef.current = false
    setDirty(false)
    setApiKey('')
  }

  const test = async () => {
    try {
      const r = await api.post<{ ok: boolean; status: ModelAPIStatus }>(
        '/api/admin/system/model-api/test', payload(),
      )
      setTested(r.status)
    } catch (e) {
      setToast(humanize(e))
    }
  }

  const st = tested ?? data.model_api
  const [apiText, apiTone] = API_LABEL[st.state] ?? [st.state, 'info']
  const datalist = `model-api-options-${useId().replace(/:/g, '')}`

  return (
    <section className="card p-5">
      <PanelTitle title="模型 API（本地 / 云端）" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={apiTone}>{apiText}</Badge>
        <div className="ml-2 flex gap-2">
          <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void test()}>
            测试连接
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'modelsave' ? '保存中…' : '保存并应用'}
          </Button>
        </div>
      </PanelTitle>

      <p className="mb-3 text-xs text-slate-500">
        只接一个已经在跑的 OpenAI 兼容服务（需提供 <code className="font-mono">/v1/models</code> 与
        <code className="font-mono"> /v1/chat/completions</code>）。本机的 Ollama / LM Studio /
        llama.cpp 与云端地址在代码里没有区别，填哪就是哪。
      </p>

      <div className="grid gap-3 md:grid-cols-2">
        <Field label="接口地址" className="md:col-span-2"
          hint="只填 host:port 也行，会自动补 http:// 与 /v1">
          <input className="input w-full font-mono text-xs" value={baseUrl}
            placeholder="http://127.0.0.1:11434/v1" onChange={(e) => { touch(); setBaseUrl(e.target.value) }} />
        </Field>
        <Field label="模型名" hint="留空 = 取接口上报的第一个模型">
          <input className="input w-full font-mono text-xs" value={model} list={datalist}
            placeholder="qwen2.5-vl:7b" onChange={(e) => { touch(); setModel(e.target.value) }} />
          <datalist id={datalist}>
            {(st.models ?? []).map((m) => <option key={m} value={m} />)}
          </datalist>
        </Field>
        <Field label="超时（秒）">
          <input className="input w-full font-mono text-xs" inputMode="numeric" value={timeout}
            onChange={(e) => { touch(); setTimeoutSec(e.target.value.replace(/\D/g, '').slice(0, 3)) }} />
        </Field>
        <Field label="API Key" className="md:col-span-2"
          hint={cfg.api_key_set ? '已设置；留空表示不修改' : '本机服务通常不需要，云端必填'}>
          <input className="input w-full font-mono text-xs" type="password" autoComplete="off"
            value={apiKey} placeholder={cfg.api_key_set ? '已设置，留空不修改' : '可留空'}
            onChange={(e) => { touch(); setApiKey(e.target.value) }} />
        </Field>
      </div>

      {(data.model_api_presets ?? []).length > 0 && (
        <div className="mt-3">
          <span className="text-xs text-slate-500">快速填入：</span>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {(data.model_api_presets ?? []).map((p) => (
              <button key={p.name} type="button" title={p.note}
                className="chip bg-ink-700 text-slate-600 transition-colors hover:text-brand-400"
                onClick={() => {
                  touch()
                  setBaseUrl(p.base_url)
                  if (p.model) setModel(p.model)
                }}>
                {p.name}{p.needs_key ? ' · 需 Key' : ''}
              </button>
            ))}
          </div>
        </div>
      )}

      <Note tone={st.state === 'ready' ? 'ok' : 'warn'} className="mt-3">
        {st.message || '尚未探测'}
        {st.latency_ms ? `（${st.latency_ms} ms）` : ''}
      </Note>

      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="实际地址" v={st.base_url || '—'} />
        <Row k="生效模型" v={st.model || '（自动）'} />
        <Row k="可用模型" v={String((st.models ?? []).length)} />
        <Row k="配置文件" v="data/model_api.json" />
      </dl>
    </section>
  )
}
