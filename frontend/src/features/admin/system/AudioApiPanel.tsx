/**
 * 语音 API（可选）：学生提问的识别与告警/回答的朗读，走服务端还是留在浏览器。
 *
 * 判定口径只有「模型名」：
 *   - 识别模型留空 → 浏览器识别（不支持时退回打字）；
 *   - 合成模型留空 → 浏览器朗读（离线、零依赖）；
 *   - 两个都留空 = 语音交互用浏览器能力，但总开关仍开着。
 * 地址/密钥留空时复用「模型 API」那一份，只有音频服务单独部署才需要另填。
 */
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Field, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type {
  AudioAPISaveResult,
  AudioAPITestResult,
  SystemStatus,
} from '@/features/admin/system/types'

const MODE_TEXT: Record<string, [string, string]> = {
  server: ['服务端', 'ok'],
  browser: ['浏览器', 'info'],
  off: ['已关闭', 'warn'],
  none: ['已关闭', 'warn'],
}

export function AudioApiPanel({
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
  const cfg = data.audio_api.config
  const [enabled, setEnabled] = useState(cfg.enabled)
  const [asrModel, setAsrModel] = useState(cfg.asr_model)
  const [ttsModel, setTtsModel] = useState(cfg.tts_model)
  const [baseUrl, setBaseUrl] = useState(cfg.base_url)
  const [apiKey, setApiKey] = useState('')
  const [asrLang, setAsrLang] = useState(cfg.asr_language)
  const [voice, setVoice] = useState(cfg.tts_voice)
  const [timeout, setTimeoutSec] = useState(String(cfg.timeout))
  const [tested, setTested] = useState<AudioAPITestResult | null>(null)
  const [dirty, setDirty] = useState(false)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current) return
    setEnabled(cfg.enabled)
    setAsrModel(cfg.asr_model)
    setTtsModel(cfg.tts_model)
    setBaseUrl(cfg.base_url)
    setAsrLang(cfg.asr_language)
    setVoice(cfg.tts_voice)
    setTimeoutSec(String(cfg.timeout))
  }, [cfg.enabled, cfg.asr_model, cfg.tts_model, cfg.base_url, cfg.asr_language,
    cfg.tts_voice, cfg.timeout])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const payload = () => ({
    enabled,
    asr_model: asrModel.trim(),
    tts_model: ttsModel.trim(),
    base_url: baseUrl.trim(),
    api_key: apiKey,
    asr_language: asrLang.trim() || 'zh',
    tts_voice: voice.trim() || 'alloy',
    timeout: Number(timeout) || 30,
  })

  const save = async () => {
    const box: { verify: AudioAPITestResult | null } = { verify: null }
    await act(
      'audiosave',
      async () => {
        const r = await api.put<AudioAPISaveResult>('/api/admin/system/audio-api', payload())
        box.verify = r.verify ?? null
      },
      '语音配置已保存并生效（学生端刷新页面即可）',
    )
    dirtyRef.current = false
    setDirty(false)
    setApiKey('')
    setTested(box.verify)
  }

  const test = async () => {
    try {
      const r = await api.post<AudioAPITestResult>('/api/admin/system/audio-api/test', payload())
      setTested(r)
    } catch (e) {
      setToast(humanize(e))
    }
  }

  const asrMode = dirty ? (enabled ? (asrModel.trim() ? 'server' : 'browser') : 'off')
    : data.audio_api.asr_mode
  const ttsMode = dirty ? (enabled ? (ttsModel.trim() ? 'server' : 'browser') : 'none')
    : data.audio_api.tts_mode
  const [asrText, asrTone] = MODE_TEXT[asrMode] ?? [asrMode, 'info']
  const [ttsText, ttsTone] = MODE_TEXT[ttsMode] ?? [ttsMode, 'info']
  const effectiveBase = baseUrl.trim() || data.audio_api.base_url
  const reused = !baseUrl.trim() && data.audio_api.using_model_api

  return (
    <section className="card p-5">
      <PanelTitle title="语音 API（可选）" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={asrTone}>识别：{asrText}</Badge>
        <Badge tone={ttsTone}>朗读：{ttsText}</Badge>
        <div className="ml-2 flex gap-2">
          <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void test()}>
            测试连接
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'audiosave' ? '保存并校验中…' : '保存并生效'}
          </Button>
        </div>
      </PanelTitle>

      <label className="mb-3 flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={enabled} onChange={(e) => { touch(); setEnabled(e.target.checked) }} />
        启用语音交互（关掉后学生端只显示文字告警）
      </label>

      <div className="grid gap-3 md:grid-cols-2">
        <Field label="识别模型（ASR）" hint="留空 = 浏览器识别；如 whisper-1 / whisper-large-v3">
          <input className="input w-full font-mono text-xs" value={asrModel} disabled={!enabled}
            placeholder="whisper-1" onChange={(e) => { touch(); setAsrModel(e.target.value) }} />
        </Field>
        <Field label="合成模型（TTS）" hint="留空 = 浏览器朗读；如 tts-1">
          <input className="input w-full font-mono text-xs" value={ttsModel} disabled={!enabled}
            placeholder="tts-1" onChange={(e) => { touch(); setTtsModel(e.target.value) }} />
        </Field>
        <Field label="接口地址" hint="留空 = 复用「模型 API」的地址">
          <input className="input w-full font-mono text-xs" value={baseUrl} disabled={!enabled}
            placeholder="留空则复用模型 API" onChange={(e) => { touch(); setBaseUrl(e.target.value) }} />
        </Field>
        <Field label="API Key" hint={cfg.api_key_set ? '已设置；留空表示不修改（复用模型 API 时也可留空）' : '留空 = 复用模型 API 的密钥'}>
          <input className="input w-full font-mono text-xs" type="password" autoComplete="off"
            value={apiKey} disabled={!enabled}
            placeholder={cfg.api_key_set ? '已设置，留空不修改' : '可留空'}
            onChange={(e) => { touch(); setApiKey(e.target.value) }} />
        </Field>
        <Field label="识别语言">
          <input className="input w-full font-mono text-xs" value={asrLang} disabled={!enabled}
            onChange={(e) => { touch(); setAsrLang(e.target.value) }} />
        </Field>
        <Field label="合成音色">
          <input className="input w-full font-mono text-xs" value={voice} disabled={!enabled}
            onChange={(e) => { touch(); setVoice(e.target.value) }} />
        </Field>
        <Field label="超时（秒）">
          <input className="input w-full font-mono text-xs" inputMode="numeric" value={timeout}
            disabled={!enabled}
            onChange={(e) => { touch(); setTimeoutSec(e.target.value.replace(/\D/g, '').slice(0, 3)) }} />
        </Field>
      </div>

      {tested && (
        <Note tone={tested.ok ? 'ok' : 'warn'} className="mt-3">
          {tested.message}
          {tested.tts?.message ? `；${tested.tts.message}` : ''}
        </Note>
      )}

      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="实际地址" v={effectiveBase || '—'} />
        <Row k="地址来源" v={reused ? '复用模型 API' : '本面板填写'} />
        <Row k="密钥" v={data.audio_api.api_key_set ? '已设置' : '未设置'} />
        <Row k="配置文件" v="data/audio_api.json" />
      </dl>
    </section>
  )
}
