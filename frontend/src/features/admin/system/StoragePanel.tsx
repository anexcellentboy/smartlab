/**
 * 数据加密与存储。
 *
 * 两件事放在一起，因为管理员在同一个决策里回答：
 *   - 数据是不是加密存的（AES-256-GCM，密钥来源与指纹，只读展示）；
 *   - 文件存在哪（本地磁盘 / 管理员接入的 S3 兼容对象存储）。
 *
 * 「是否接入外部存储」只有一个开关：关掉立刻回到本地磁盘。已经写到对象存储的
 * 录像不会被删除（不替管理员删数据），读取时仍然可看。
 *
 * 表单状态与 ModelApiPanel 一致：轮询每 3 秒刷新 props，用 dirty 标记挡住回填，
 * 避免管理员正在输入时被覆盖。
 */
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Note } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { PanelTitle, Row } from '@/features/admin/system/shared'
import type { StorageTestResult, SystemStatus } from '@/features/admin/system/types'

export function StoragePanel({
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
  const cfg = data.storage_config
  const enc = data.encryption

  const [enabled, setEnabled] = useState(cfg.enabled)
  const [endpoint, setEndpoint] = useState(cfg.endpoint)
  const [bucket, setBucket] = useState(cfg.bucket)
  const [region, setRegion] = useState(cfg.region)
  const [prefix, setPrefix] = useState(cfg.prefix)
  const [accessKey, setAccessKey] = useState('')
  const [secretKey, setSecretKey] = useState('')
  const [pathStyle, setPathStyle] = useState(cfg.path_style)
  const [verifyTls, setVerifyTls] = useState(cfg.verify_tls)
  const [timeout, setTimeoutSec] = useState(String(cfg.timeout))
  const [dirty, setDirty] = useState(false)
  const [testing, setTesting] = useState(false)
  const [tested, setTested] = useState<StorageTestResult | null>(null)
  const dirtyRef = useRef(false)

  useEffect(() => {
    if (dirtyRef.current) return
    setEnabled(cfg.enabled)
    setEndpoint(cfg.endpoint)
    setBucket(cfg.bucket)
    setRegion(cfg.region)
    setPrefix(cfg.prefix)
    setPathStyle(cfg.path_style)
    setVerifyTls(cfg.verify_tls)
    setTimeoutSec(String(cfg.timeout))
  }, [cfg.enabled, cfg.endpoint, cfg.bucket, cfg.region, cfg.prefix, cfg.path_style, cfg.verify_tls, cfg.timeout])

  const touch = () => {
    dirtyRef.current = true
    setDirty(true)
    setTested(null)
  }

  const payload = () => ({
    enabled,
    provider: 's3',
    endpoint: endpoint.trim(),
    bucket: bucket.trim(),
    region: region.trim() || 'us-east-1',
    prefix: prefix.trim(),
    access_key: accessKey,
    secret_key: secretKey,
    path_style: pathStyle,
    verify_tls: verifyTls,
    timeout: Number(timeout) || 10,
  })

  const test = async () => {
    setTesting(true)
    try {
      const r = await api.post<StorageTestResult>('/api/admin/system/storage/test', payload())
      setTested(r)
      setToast(r.message || (r.ok ? '连接成功' : '连接失败'))
    } catch (e) {
      setTested(null)
      setToast(humanize(e))
    } finally {
      setTesting(false)
    }
  }

  const save = () =>
    act(
      'storagesave',
      () => api.put('/api/admin/system/storage', payload()),
      enabled ? '已接入外部存储，新录像与关键帧会直接写入对象存储' : '已切回本地存储',
    ).then(() => {
      dirtyRef.current = false
      setDirty(false)
      setAccessKey('')
      setSecretKey('')
      setTested(null)
    })

  const external = tested ? tested.ok : data.storage.external
  const tone = enc.available ? (external ? 'brand' : 'ok') : 'danger'
  const badge = enc.available
    ? external
      ? '加密存储 · 外部对象存储'
      : '加密存储 · 本地磁盘'
    : '密钥不可用'

  return (
    <section className="card p-5">
      <PanelTitle title="数据加密与存储" hint={dirty ? '有未保存的修改' : undefined}>
        <Badge tone={tone}>{badge}</Badge>
        <div className="ml-2 flex gap-2">
          <Button variant="ghost" size="sm" disabled={busy !== null || testing} onClick={() => void test()}>
            {testing ? '连接中…' : '测试连接'}
          </Button>
          <Button size="sm" disabled={busy !== null} onClick={() => void save()}>
            {busy === 'storagesave' ? '保存中…' : '保存并应用'}
          </Button>
        </div>
      </PanelTitle>

      <p className="mb-3 text-xs text-slate-500">
        实验数据（实验内容、查验点、过程记录、复盘、档案）与账号凭据在写入时自动加密：
        {enc.algorithm} 字段级加密，密文以 <code className="font-mono text-slate-600">{enc.prefix}</code>
        开头落盘。账号密码使用 bcrypt 单向哈希，不可逆。标题、时间等检索必需字段保持明文，
        否则列表与登录无法工作。
      </p>

      <dl className="mb-4 grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs md:grid-cols-4">
        <Row k="加密算法" v={enc.algorithm} />
        <Row k="密钥来源" v={enc.source === 'env' ? '环境变量 LAB_DATA_KEY' : '数据目录 lab.key'} />
        <Row k="密钥指纹" v={enc.key_id || '—'} />
        <Row k="当前存储" v={data.storage.backend} />
      </dl>

      {!enc.available && (
        <Note tone="danger" title="加密密钥不可用，敏感字段无法解密" className="mb-3">
          {enc.message}。请恢复 data/lab.key（或设置 LAB_DATA_KEY）后重启；不要在这个状态下继续使用系统。
        </Note>
      )}
      {enc.available && enc.source === 'file' && (
        <Note tone="warn" title="备份提醒" className="mb-3">
          {enc.message}。只备份 lab.db 而不备份 lab.key，换机器后数据将无法解密。
        </Note>
      )}

      <label className="mb-3 flex items-center gap-2 text-xs text-slate-700">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => {
            touch()
            setEnabled(e.target.checked)
          }}
        />
        接入专用存储服务（S3 兼容对象存储）
        <span className="text-slate-500">
          开启后新录像与关键帧直接写入外部存储；关闭立即回到本地磁盘，已上传对象不删除
        </span>
      </label>

      <div className="grid gap-3 md:grid-cols-4">
        <label className="label md:col-span-2">
          存储地址（Endpoint）
          <input
            className="input w-full font-mono text-xs"
            placeholder="http://127.0.0.1:9000 或 https://s3.example.com"
            value={endpoint}
            onChange={(e) => {
              touch()
              setEndpoint(e.target.value)
            }}
          />
        </label>
        <label className="label">
          桶名（Bucket）
          <input
            className="input w-full font-mono text-xs"
            placeholder="smartlab"
            value={bucket}
            onChange={(e) => {
              touch()
              setBucket(e.target.value)
            }}
          />
        </label>
        <label className="label">
          区域（Region）
          <input
            className="input w-full font-mono text-xs"
            placeholder="us-east-1"
            value={region}
            onChange={(e) => {
              touch()
              setRegion(e.target.value)
            }}
          />
        </label>
        <label className="label">
          对象前缀
          <input
            className="input w-full font-mono text-xs"
            placeholder="smartlab"
            value={prefix}
            onChange={(e) => {
              touch()
              setPrefix(e.target.value)
            }}
          />
        </label>
        <label className="label">
          Access Key
          <input
            className="input w-full font-mono text-xs"
            type="password"
            autoComplete="off"
            placeholder={cfg.access_key_set ? '已设置，留空不修改' : '访问密钥 ID'}
            value={accessKey}
            onChange={(e) => {
              touch()
              setAccessKey(e.target.value)
            }}
          />
        </label>
        <label className="label">
          Secret Key
          <input
            className="input w-full font-mono text-xs"
            type="password"
            autoComplete="off"
            placeholder={cfg.secret_key_set ? '已设置，留空不修改' : '访问密钥'}
            value={secretKey}
            onChange={(e) => {
              touch()
              setSecretKey(e.target.value)
            }}
          />
        </label>
        <label className="label">
          超时（秒）
          <input
            className="input w-full font-mono text-xs"
            inputMode="numeric"
            value={timeout}
            onChange={(e) => {
              touch()
              setTimeoutSec(e.target.value.replace(/\D/g, '').slice(0, 3))
            }}
          />
        </label>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-4 text-xs text-slate-600">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={pathStyle}
            onChange={(e) => {
              touch()
              setPathStyle(e.target.checked)
            }}
          />
          Path 风格（MinIO 等自建服务需要）
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={verifyTls}
            onChange={(e) => {
              touch()
              setVerifyTls(e.target.checked)
            }}
          />
          校验 HTTPS 证书
        </label>
      </div>

      {tested && (
        <p className={`mt-2 text-xs ${tested.ok ? 'text-ok-400' : 'text-danger-500'}`}>
          {tested.message}
          {tested.latency_ms > 0 && `（${tested.latency_ms} ms）`}
        </p>
      )}
      <p className="mt-2 text-xs text-slate-500">
        访问密钥以密文形式保存在数据目录，页面与接口都不会回显明文。
        支持 AWS S3、MinIO、腾讯云 COS、七牛等 S3 兼容服务。
      </p>
    </section>
  )
}
