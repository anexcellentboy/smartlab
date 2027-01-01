/** 学生端：我的实验 / 进行中的课，加入后进入实验控制台。
 *
 * 预习不再只是「标题 + 前 4 条查验点」：点开卡片即可看到完整的实验简介、
 * 实验步骤、全部查验点（含判定标准与提示）与危险红线 —— 学生上课前就能
 * 知道会被怎么判定，减少「照着做也不知道哪里不对」的情况。
 */
import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ExperimentContent } from '@/components/ExperimentContent'
import { SearchInput } from '@/components/SearchInput'
import { Badge, Button, Empty, ErrorBox, Modal, Note, PageHeader, SkeletonRows } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { matchKeyword } from '@/lib/search'
import type { Experiment, SessionInfo } from '@/lib/types'

/** 预习详情：实验简介 / 步骤 / 全部查验点 / 危险红线 */
function ExperimentDetail({
  exp,
  onClose,
  onJoin,
}: {
  exp: Experiment
  onClose: () => void
  onJoin: (sessionId: number) => void
}) {
  return (
    <div className="space-y-5">
      {exp.preview && (
        <Note tone="brand">
          <div className="flex items-center gap-1.5 text-xs font-medium text-brand-600">
            <span className="size-1.5 rounded-full bg-brand-500" />
            {exp.preview.teacher_name} 老师推送的预习
            {!exp.preview.from_my_teacher && <span className="font-normal text-slate-500">（跨班推荐）</span>}
          </div>
          {exp.preview.note && <p className="mt-1 text-[0.8125rem] leading-relaxed text-slate-700">{exp.preview.note}</p>}
          {(exp.preview.lab_name || exp.preview.location || exp.preview.class_time) && (
            <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[0.8125rem] text-slate-700">
              {exp.preview.lab_name && (
                <span>
                  <span className="text-slate-500">实验室 · </span>
                  {exp.preview.lab_name}
                </span>
              )}
              {exp.preview.location && (
                <span>
                  <span className="text-slate-500">地点 · </span>
                  {exp.preview.location}
                </span>
              )}
              {exp.preview.class_time && (
                <span>
                  <span className="text-slate-500">实验课时间 · </span>
                  {exp.preview.class_time}
                </span>
              )}
            </div>
          )}
        </Note>
      )}

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge tone="info">{exp.subject || '未分科'}</Badge>
        {exp.grade && <Badge tone="unknown">{exp.grade}</Badge>}
        <Badge tone="unknown">{exp.checkpoints.length} 个查验点</Badge>
        {(exp.equipment?.length ?? 0) > 0 && <Badge tone="unknown">{exp.equipment!.length} 项器材</Badge>}
        {exp.danger_rules.length > 0 && <Badge tone="danger">{exp.danger_rules.length} 条红线</Badge>}
        {exp.live_session && <Badge tone="pass">进行中</Badge>}
        {exp.teacher_name && <span className="ml-auto text-slate-500">授课教师 · {exp.teacher_name}</span>}
      </div>

      <ExperimentContent exp={exp} />

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-ink-600 pt-4">
        {exp.live_session ? (
          <>
            <span className="mr-auto text-xs text-slate-500">这节课正在进行，可以直接进入</span>
            <Button variant="ghost" onClick={onClose}>
              关闭
            </Button>
            <Button onClick={() => onJoin(exp.live_session!.id)}>进入实验</Button>
          </>
        ) : (
          <>
            <span className="mr-auto text-xs text-slate-500">老师开始实验课后，可在「进行中的实验课」里进入</span>
            <Button variant="ghost" onClick={onClose}>
              关闭
            </Button>
          </>
        )}
      </div>
    </div>
  )
}

export default function StudentHome() {
  const nav = useNavigate()
  const [experiments, setExperiments] = useState<Experiment[]>([])
  const [live, setLive] = useState<SessionInfo[]>([])
  const [code, setCode] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  /** 当前打开详情的实验（null = 未打开） */
  const [detail, setDetail] = useState<Experiment | null>(null)
  /** 预习列表的搜索：按标题、科目、年级、查验点找 */
  const [keyword, setKeyword] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [e, l] = await Promise.all([
        api.get<{ items: Experiment[] }>('/api/student/experiments'),
        api.get<{ items: SessionInfo[] }>('/api/student/sessions/live'),
      ])
      setExperiments(e.items)
      setLive(l.items)
      setErr(null)
    } catch (e1) {
      setErr(humanize(e1))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const joinByCode = (e: React.FormEvent) => {
    e.preventDefault()
    if (!code.trim()) return
    nav(`/student/join?passcode=${encodeURIComponent(code.trim())}`)
  }

  /** 打开预习详情：若是老师推送的，顺手标记已读（失败不影响阅读） */
  const openDetail = (e: Experiment) => {
    const unread = !!e.preview && !e.preview.read
    const next = unread && e.preview ? { ...e, preview: { ...e.preview, read: true } } : e
    setDetail(next)
    if (unread) {
      setExperiments((prev) => prev.map((x) => (x.id === e.id ? next : x)))
      void api.post(`/api/student/experiments/${e.id}/preview-read`).catch(() => {
        /* 已读标记失败不影响预习，下次打开会重试 */
      })
    }
  }

  const visibleExperiments = experiments.filter((e) =>
    matchKeyword(
      keyword,
      e.title,
      e.subject,
      e.grade,
      e.description,
      ...e.checkpoints.map((c) => c.name),
      // 器材也能搜：学生常按「显微镜」「滴定管」找要预习的实验
      ...(e.equipment ?? []).map((x) => x.name),
    ),
  )

  if (loading)
    return (
      <div className="space-y-6">
        <PageHeader title="我的实验" desc="进入实验后会自动开启摄像头与麦克风，请在教师机旁操作" />
        <SkeletonRows rows={4} />
      </div>
    )
  if (err) return <ErrorBox message={err} onRetry={() => void load()} />

  return (
    <div className="space-y-6">
      <PageHeader
        title="我的实验"
        desc="进入实验后会自动开启摄像头与麦克风，请在教师机旁操作"
        actions={
          <form onSubmit={joinByCode} className="flex gap-2">
            <input
              className="input w-40 text-center font-mono tracking-[0.2em]"
              placeholder="课堂口令"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              aria-label="课堂口令"
            />
            <Button type="submit">加入</Button>
          </form>
        }
      />

      <section>
        <h2 className="section-title mb-3">进行中的实验课</h2>
        {live.length === 0 ? (
          <div className="empty-dashed">
            <span>老师还没有开始实验课，先看看下方的实验内容预习。</span>
          </div>
        ) : (
          <div className="grid gap-3 md:grid-cols-2">
            {live.map((s) => (
              <div key={s.id} className="card card-hover flex items-center justify-between gap-3 p-5">
                <div className="min-w-0">
                  <div className="truncate text-[0.9375rem] font-semibold tracking-[-0.01em] text-slate-900">{s.title}</div>
                  <div className="mt-0.5 text-xs text-slate-500">
                    {s.experiment_title} · <span className="num">{s.students}</span> 人已加入
                  </div>
                </div>
                <Button size="sm" onClick={() => nav(`/student/join?session=${s.id}`)}>
                  进入实验
                </Button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="section-title mb-0">实验预习</h2>
          {experiments.length > 0 && (
            <SearchInput
              value={keyword}
              onChange={setKeyword}
              placeholder="搜索实验名称 / 科目 / 查验点"
              ariaLabel="搜索实验预习"
              className="w-64"
            />
          )}
        </div>
        {experiments.length === 0 ? (
          <Empty text="老师还没有发布实验" />
        ) : visibleExperiments.length === 0 ? (
          <Empty
            text={`没有匹配「${keyword.trim()}」的实验`}
            action={
              <Button size="sm" variant="ghost" onClick={() => setKeyword('')}>
                清除搜索
              </Button>
            }
          />
        ) : (
          <div className="grid gap-3 md:grid-cols-2">
            {visibleExperiments.map((e) => (
              <div
                key={e.id}
                role="button"
                tabIndex={0}
                onClick={() => openDetail(e)}
                onKeyDown={(ev) => {
                  if (ev.key === 'Enter' || ev.key === ' ') {
                    ev.preventDefault()
                    openDetail(e)
                  }
                }}
                className="card card-hover cursor-pointer p-5 focus-visible:ring-2 focus-visible:ring-brand-500/40"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="line-clamp-2 text-[0.9375rem] font-semibold tracking-[-0.01em] text-slate-900">{e.title}</div>
                    <div className="mt-0.5 text-xs text-slate-500">
                      {[e.subject || '未分科', e.grade].filter(Boolean).join(' · ')} ·{' '}
                      <span className="num">{e.checkpoints.length}</span> 个查验点
                      {(e.equipment?.length ?? 0) > 0 && (
                        <>
                          {' '}
                          · <span className="num">{e.equipment!.length}</span> 项器材
                        </>
                      )}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    {e.preview && <Badge tone="info">老师推送</Badge>}
                    {e.live_session && <Badge tone="pass">进行中</Badge>}
                  </div>
                </div>

                {e.preview?.note && (
                  <p className="mt-1.5 line-clamp-1 text-xs text-brand-600">
                    推送留言 · {e.preview.note}
                  </p>
                )}

                {(e.preview?.lab_name || e.preview?.location || e.preview?.class_time) && (
                  <p className="mt-1 line-clamp-1 text-xs text-slate-500">
                    {[
                      e.preview?.lab_name && `实验室 · ${e.preview.lab_name}`,
                      e.preview?.location && `地点 · ${e.preview.location}`,
                      e.preview?.class_time && `上课时间 · ${e.preview.class_time}`,
                    ]
                      .filter(Boolean)
                      .join('  ')}
                  </p>
                )}

                {e.description && <p className="mt-2 line-clamp-2 text-xs text-slate-600">{e.description}</p>}

                <ul className="mt-2 space-y-0.5 text-xs text-slate-600">
                  {e.checkpoints.slice(0, 4).map((c) => (
                    <li key={c.id} className="truncate">
                      · {c.name}
                      {c.criteria ? <span className="text-slate-500">（{c.criteria}）</span> : null}
                    </li>
                  ))}
                  {e.checkpoints.length > 4 && <li className="text-slate-500">…共 {e.checkpoints.length} 项</li>}
                </ul>

                <div className="mt-3 flex items-center justify-between border-t border-ink-600/70 pt-2.5">
                  <span className="text-xs text-slate-500">
                    {e.danger_rules.length > 0 ? `${e.danger_rules.length} 条红线` : '预习要点'}
                  </span>
                  <span className="text-xs font-medium text-brand-500">查看全部内容 →</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <Modal
        open={!!detail}
        title={detail?.title ?? ''}
        onClose={() => setDetail(null)}
        width="max-w-2xl"
      >
        {detail && (
          <ExperimentDetail
            exp={detail}
            onClose={() => setDetail(null)}
            onJoin={(sid) => nav(`/student/join?session=${sid}`)}
          />
        )}
      </Modal>
    </div>
  )
}
