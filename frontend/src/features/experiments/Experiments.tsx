/**
 * 统一实验库：教师与管理员共用，全校共享、人人可编辑。
 *
 * - 任何教师都能编辑、删除任一实验（后端 can_edit / can_delete 对全体教师均为 true），
 *   不区分作者、不再需要「复制到我的」；
 * - 删除仍有数据安全闸门：上课中不可删、会误删其他教师历史课堂时拦截；
 * - 管理员进来是为了维护全校实验，不开课；
 * - 教师可以「开课」并顺便选择实验室，学生加入后就会看到座位表。
 */
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { FilterBar } from '@/components/FilterBar'
import { PushPreviewModal } from '@/components/PushPreviewModal'
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, PageHeader } from '@/components/ui'
import { api, humanize } from '@/lib/api'
import { useExperiments } from '@/lib/queries'
import { matchKeyword } from '@/lib/search'
import type { Experiment, LabRoom } from '@/lib/types'
import { useAuth } from '@/features/auth/authStore'

import { ExperimentEditor } from '@/features/experiments/ExperimentEditor'


export default function Experiments() {
  /** 操作类错误；列表本身的错误走 useAsync */
  const [err, setErr] = useState<string | null>(null)
  const [editing, setEditing] = useState<Experiment | 'new' | null>(null)
  const [starting, setStarting] = useState<number | null>(null)
  /** 正在推送预习的实验（null = 未打开推送弹窗） */
  const [pushFor, setPushFor] = useState<Experiment | null>(null)
  // 开课前选实验室：可选（不选就是「不排座位」的老行为）
  const [startFor, setStartFor] = useState<Experiment | null>(null)
  const [labs, setLabs] = useState<LabRoom[]>([])
  const [labId, setLabId] = useState('')
  // 开课选项：这节课是否开启 AI 实时查验（与实验本身无关，同实验不同班上法不同）
  const [aiCheck, setAiCheck] = useState(true)
  /** 列表筛选：空串表示全部 */
  const [fGrade, setFGrade] = useState('')
  const [fSubject, setFSubject] = useState('')
  /** 关键词搜索：匹配标题、简介、科目年级、创建教师与查验点名 */
  const [keyword, setKeyword] = useState('')
  const navigate = useNavigate()
  const role = useAuth((s) => s.user?.role)
  const isAdmin = role === 'admin'

  // 实验库只有一个视图：全校共享池（管理员与教师建的实验都在里面）
  const list = useExperiments(fGrade, fSubject)
  const client = useQueryClient()
  const all = list.data?.items ?? []
  // 关键词在前端过滤：接口已经返回全量共享池，切换关键词不必重新请求
  const items = all.filter((e) =>
    matchKeyword(
      keyword,
      e.title,
      e.description,
      e.subject,
      e.grade,
      e.teacher_name,
      ...e.checkpoints.map((c) => c.name),
      // 按器材找实验：开学前统一备料时最常用
      ...(e.equipment ?? []).map((x) => x.name),
    ),
  )
  const error = err ?? (list.error ? humanize(list.error) : null)

  const remove = async (e: Experiment) => {
    if (!window.confirm(`删除实验「${e.title}」？已结束的历史数据不受影响。`)) return
    try {
      await api.del(`/api/teacher/experiments/${e.id}`)
      await client.invalidateQueries({ queryKey: ['experiments'] })
    } catch (e1) {
      setErr(humanize(e1))
    }
  }

  // 公用实验库直接调用：共享实验不复制也能开课，课堂上会用原实验的查验点
  const openStart = async (e: Experiment) => {
    if (e.checkpoints.length === 0) {
      setErr('该实验还没有查验点，无法开课')
      return
    }
    setStartFor(e)
    setLabId('')
    setAiCheck(true)
    try {
      const r = await api.get<{ items: LabRoom[] }>('/api/labs')
      setLabs(r.items.filter((l) => l.active))
    } catch {
      setLabs([])          // 实验室库取不到不影响开课，只是没有座位表
    }
  }

  const start = async () => {
    if (!startFor) return
    setStarting(startFor.id)
    try {
      await api.post('/api/teacher/sessions', {
        experiment_id: startFor.id,
        lab_id: labId ? Number(labId) : null,
        ai_auto_check: aiCheck,
      })
      setStartFor(null)
      navigate('/teacher')   // 看板按时间倒序加载，会自动选中最新的这节直播课
    } catch (e1) {
      setErr(humanize(e1))
    } finally {
      setStarting(null)
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={isAdmin ? '实验库管理' : '实验与查验点'}
        desc={
          isAdmin
            ? '管理员视角：全校实验的查验点与危险红线可在此统一维护；开课仍由任课教师发起'
            : '实验库对全校教师共享：任何实验都能直接查看、编辑与开课，无需复制；改动会记录到审计日志'
        }
        actions={
          <Button onClick={() => setEditing('new')}>新建实验</Button>
        }
      />

      {error && <ErrorBox message={error} />}

      {/* 关键词搜索 + 年级/科目筛选：选项来自统一字典 */}
      <FilterBar
        fields={[
          {
            type: 'search',
            value: keyword,
            placeholder: '搜索实验名称 / 查验点 / 科目',
            onChange: setKeyword,
          },
          { type: 'meta', kind: 'grade', value: fGrade, placeholder: '全部年级', onChange: setFGrade },
          { type: 'meta', kind: 'subject', value: fSubject, placeholder: '全部科目', onChange: setFSubject },
        ]}
        onClear={() => {
          setKeyword('')
          setFGrade('')
          setFSubject('')
        }}
      />

      {list.isLoading ? (
        <Loading />
      ) : items.length === 0 ? (
        all.length === 0 && !fGrade && !fSubject ? (
          <Empty
            text="还没有实验"
            action={
              <Button size="sm" onClick={() => setEditing('new')}>
                建一个
              </Button>
            }
          />
        ) : (
          <Empty
            text={
              keyword.trim()
                ? `没有匹配「${keyword.trim()}」的实验`
                : '没有符合年级 / 科目筛选的实验'
            }
            action={
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setKeyword('')
                  setFGrade('')
                  setFSubject('')
                }}
              >
                清除筛选
              </Button>
            }
          />
        )
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {items.map((e) => (
            <div key={e.id} className="card card-hover p-5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="truncate text-[0.9375rem] font-semibold tracking-[-0.01em] text-slate-900">{e.title}</div>
                  <div className="mt-0.5 text-xs text-slate-500">
                    {[e.subject || '未分科', e.grade].filter(Boolean).join(' · ')} ·{' '}
                    <span className="num">{e.checkpoints.length}</span> 个查验点 ·{' '}
                    <span className="num">{e.danger_rules.length}</span> 条红线 ·{' '}
                    <span className="num">{e.equipment?.length ?? 0}</span> 项器材
                  </div>
                  <div className="mt-0.5 text-xs text-slate-500">
                    {e.is_mine ? '我创建' : `由 ${e.teacher_name ?? '其他教师'} 创建`} · 全校共享 · 均可编辑
                  </div>
                </div>
                <div className="flex shrink-0 gap-1">
                  {/* 开课对本人实验和公用实验都可用：共享实验直接调用，不必先复制。
                      管理员只维护实验库，不代教师开课。 */}
                  {!isAdmin && (
                    <Button size="sm" onClick={() => openStart(e)} disabled={starting === e.id}>
                      {starting === e.id ? '开课中…' : '开课'}
                    </Button>
                  )}
                  {/* 推送只是教师行为：把实验推荐给本班学生的预习列表，管理员没有学生 */}
                  {!isAdmin && (
                    <Button size="sm" variant="ghost" onClick={() => setPushFor(e)}>
                      推送预习
                    </Button>
                  )}
                  {/* 编辑、删除对全校教师与管理员开放（权限一致，不区分作者）。
                      删除仍有后端数据安全闸门：上课中/会误删他人历史时返回 409。 */}
                  <Button size="sm" variant="ghost" onClick={() => setEditing(e)}>
                    编辑
                  </Button>
                  {e.can_delete && (
                    <Button size="sm" variant="ghost" onClick={() => remove(e)}>
                      删除
                    </Button>
                  )}
                </div>
              </div>
              {e.description && <p className="mt-2 line-clamp-2 text-xs text-slate-600">{e.description}</p>}
              <ul className="mt-2 flex flex-wrap gap-1">
                {e.checkpoints.slice(0, 6).map((c) => (
                  <Badge key={c.id} tone={c.danger === 'critical' ? 'danger' : c.danger === 'high' ? 'warn' : 'info'}>
                    {c.name}
                  </Badge>
                ))}
                {e.checkpoints.length > 6 && <Badge tone="unknown">+{e.checkpoints.length - 6}</Badge>}
              </ul>
            </div>
          ))}
        </div>
      )}

      {pushFor && <PushPreviewModal exp={pushFor} onClose={() => setPushFor(null)} />}

      {editing && (
        <ExperimentEditor
          initial={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null)
            await client.invalidateQueries({ queryKey: ['experiments'] })
          }}
        />
      )}

      <Modal open={!!startFor} title={`开课 · ${startFor?.title ?? ''}`} onClose={() => setStartFor(null)}>
        <div className="space-y-3">
          <Field
            label="实验室（可选，选了学生加入后按座位表选座）"
            htmlFor="start-lab"
            hint={
              labs.length === 0
                ? '还没有实验室，可先到「实验室与座位表」建一间，或直接开课（不排座位）。'
                : undefined
            }
          >
            <select id="start-lab" className="input" value={labId} onChange={(e) => setLabId(e.target.value)}>
              <option value="">不排座位</option>
              {labs.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                  {l.code ? `（${l.code}）` : ''} · 可用 {l.seat_total} 座
                </option>
              ))}
            </select>
          </Field>
          <Field label="AI 实时查验" hint="开课选项，只作用于本节课：关掉后学生端仍录像采集，但不做自动判定，由老师现场巡查。">
            <label className="flex items-center gap-2 text-sm text-slate-700">
              <input type="checkbox" checked={aiCheck} onChange={(e) => setAiCheck(e.target.checked)} />
              开启 AI 实时查验（自动判定查验点并提醒学生）
            </label>
          </Field>
          <p className="text-xs text-slate-500">
            开课后会生成 6 位课堂口令，学生用口令加入并选座；教师端看板可看到每个人的座位号。
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setStartFor(null)}>
              取消
            </Button>
            <Button disabled={starting !== null} onClick={start}>
              {starting !== null ? '开课中…' : '开课'}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
