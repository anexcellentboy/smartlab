/** 系统运维页面的数据类型（页面拆成多个面板后共用一份，避免各写各的）。 */
export type ModelAPIStatus = {
  state: 'ready' | 'unreachable' | 'unconfigured' | 'unknown'
  base_url: string
  model: string
  models: string[]
  message: string
  latency_ms: number
  checked_at: number
}

export type ModelAPIConfig = {
  base_url: string
  model: string
  timeout: number
  api_key_set: boolean
}

/** model / note 是「调用提示」：一键填入时顺带把推荐模型名写进去。 */
export type ModelAPIPreset = { name: string; base_url: string; needs_key: boolean; model?: string; note?: string }

/** 音频 API 是可选项：模型名留空即表示该能力留在浏览器。 */
export type AudioAPIConfig = {
  enabled: boolean
  asr_model: string
  tts_model: string
  base_url: string
  api_key_set: boolean
  asr_language: string
  tts_voice: string
  timeout: number
}

export type AudioAPIStatus = {
  config: AudioAPIConfig
  /** 识别通道；off = 语音交互整体关闭 */
  asr_mode: 'server' | 'browser' | 'off'
  /** 朗读通道；none = 语音交互整体关闭 */
  tts_mode: 'server' | 'browser' | 'none'
  /** 实际请求地址（自填优先，否则复用模型 API） */
  base_url: string
  using_model_api: boolean
  api_key_set: boolean
}

export type AudioAPITestResult = {
  ok: boolean
  state: string
  base_url: string
  message: string
  models?: string[]
  asr_mode?: string
  tts_mode?: string
  tts?: { ok: boolean | null; message: string }
}

/** 保存语音配置的返回：保存即校验，verify 是落盘后立刻探活的结果。 */
export type AudioAPISaveResult = AudioAPIStatus & { ok: boolean; verify?: AudioAPITestResult }

/** 数字人指导：内置形象或外部数字人渲染服务（可选能力，默认内置）。 */
export type DigitalHumanConfig = {
  enabled: boolean
  name: string
  avatar: string
  provider: 'builtin' | 'external' | string
  base_url: string
  api_key_set: boolean
  avatar_id: string
  render_path: string
  guide_model: string
  proactive: boolean
  speak: boolean
  timeout: number
}

export type DigitalHumanStatus = {
  config: DigitalHumanConfig
  spec: {
    enabled: boolean
    name: string
    avatar: string
    provider: string
    proactive: boolean
    speak: boolean
  }
  provider: string
  base_url: string
  ready: boolean
  message: string
  avatar_presets: { id: string; name: string; note: string }[]
  providers: { id: string; name: string; note: string }[]
  config_path: string
}

export type DigitalHumanTestResult = {
  ok: boolean
  state: string
  base_url: string
  message: string
}

export type DigitalHumanSaveResult = DigitalHumanStatus & {
  ok: boolean
  verify?: DigitalHumanTestResult
}

/**
 * 实验设计推荐的接入方式：SciencePal 平台 / 本地模型。
 * 内置学科规则库只在模型不可用时由后端兜底，不再作为可选项。
 */
export type SciencePalProviderId = 'sciencepal' | 'local'

export type SciencePalConfig = {
  provider: SciencePalProviderId
  base_url: string
  agent_id: string
  model_id: string
  timeout: number
  api_key_set: boolean
}

export type SciencePalProvider = {
  id: SciencePalProviderId
  name: string
  note: string
}

/** 推荐服务商状态：`provider` 是实际生效链路，与 config.provider 不同即表示已回落。 */
export type SciencePalStatus = {
  config: SciencePalConfig
  providers: SciencePalProvider[]
  provider: SciencePalProviderId
  ready: boolean
  message: string
  /** file = 页面上保存过；env = 老部署的 .env；default = 内置默认 */
  source: 'file' | 'env' | 'default'
  env_detected: boolean
  config_path: string
}

export type SciencePalTestResult = {
  ok: boolean
  state: string
  base_url: string
  latency_ms: number
  message: string
  /** 本地模型探活时顺带返回的模型列表（SciencePal 平台不返回） */
  models?: string[]
}

/** 保存推荐配置的返回：保存即校验，verify 是落盘后立刻探活的结果。 */
export type SciencePalSaveResult = SciencePalStatus & {
  ok: boolean
  verify?: SciencePalTestResult
}

/**
 * Qwen 专用模型：AI 实时查验与 AI 推荐查验点各用各的模型。
 * 两段配置互不干扰，改其中一个不会动到另一个的模型名或参数。
 */
export type QwenRealtimeTransport = 'chat_stream' | 'realtime_ws'

export type QwenAPIConfig = {
  enabled: boolean
  base_url: string
  api_key_set: boolean
  realtime_model: string
  realtime_transport: QwenRealtimeTransport
  realtime_ws_url: string
  realtime_timeout: number
  realtime_max_tokens: number
  realtime_temperature: number
  realtime_reuse_session: boolean
  realtime_strip_thinking: boolean
  realtime_session_idle_s: number
  realtime_max_sessions: number
  realtime_turn_timeout: number
  realtime_frame_interval_ms: number
  realtime_jpeg_quality: number
  realtime_max_frame_edge: number
  recommend_model: string
  recommend_timeout: number
  recommend_max_tokens: number
  recommend_temperature: number
  recommend_enable_thinking: boolean
  recommend_json_mode: boolean
}

export type QwenTransport = {
  id: QwenRealtimeTransport
  name: string
  note: string
}

export type QwenDefaults = {
  realtime_model: string
  recommend_model: string
  base_url: string
  realtime_ws_url: string
  realtime_transport: QwenRealtimeTransport
  realtime_frame_interval_ms: number
  realtime_jpeg_quality: number
  realtime_max_frame_edge: number
}

export type QwenAPIStatus = {
  config: QwenAPIConfig
  transports: QwenTransport[]
  /** 内置默认项：页面「恢复默认」按钮的数据源 */
  defaults: QwenDefaults
  realtime_ready: boolean
  recommend_ready: boolean
  realtime_model: string
  recommend_model: string
  message: string
  config_path: string
}

export type QwenAPITestResult = {
  ok: boolean
  state: string
  base_url: string
  latency_ms: number
  message: string
  models?: string[]
  realtime_ready: boolean
  recommend_ready: boolean
  ws_dependency: boolean | null
}

/** 数据加密状态：密钥来源与指纹（不回传密钥本身）。 */
export type EncryptionStatus = {
  available: boolean
  source: 'env' | 'file' | ''
  key_id: string
  algorithm: string
  prefix: string
  message: string
}

/** 存储后端：local = 本机 data/media；s3 = 管理员接入的外部对象存储。 */
export type StorageStatus = {
  effective: 'local' | 's3'
  external: boolean
  backend: string
  bucket: string
  endpoint: string
  prefix: string
  providers: { id: string; name: string; note: string }[]
}

export type StorageConfig = {
  enabled: boolean
  provider: string
  endpoint: string
  bucket: string
  region: string
  prefix: string
  path_style: boolean
  verify_tls: boolean
  timeout: number
  access_key_set: boolean
  secret_key_set: boolean
  configured: boolean
}

export type StorageTestResult = {
  ok: boolean
  state: string
  endpoint: string
  bucket: string
  latency_ms: number
  message: string
}

export type SystemStatus = {
  infer_mode: 'server' | 'local_edge' | 'mock'
  model_api: ModelAPIStatus
  model_api_config: ModelAPIConfig
  model_api_presets: ModelAPIPreset[]
  audio_api: AudioAPIStatus
  /** 数字人指导（内置形象 / 外部渲染服务）；老版本服务端不下发该字段 */
  digital_human_api?: DigitalHumanStatus
  /** 实验设计推荐的服务商（SciencePal / 本地模型） */
  sciencepal_api: SciencePalStatus
  /** Qwen 专用模型：实时查验 / 推荐查验点各自独立 */
  qwen_api: QwenAPIStatus
  /** 数据加密与存储后端 */
  encryption: EncryptionStatus
  storage: StorageStatus
  storage_config: StorageConfig
  port: {
    settings: { port: number; scope: 'local' | 'lan'; firewall_open: boolean; auto_open: boolean; host: string }
    current: { host: string; port: number }
    ports: {
      port: number
      scope: string
      host: string
      free: boolean
      owner: string
      reserved_ports: number[]
      lan_ips: string[]
    }
    firewall: { exists: boolean; firewall_on: boolean | null; rule: string; note?: string }
    manual_open: string
    manual_close: string
    is_windows: boolean
  }
  paths: Record<string, string>
}
