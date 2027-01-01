/**
 * 实验正文（简介 / 步骤 / 实验器材 / 全部查验点 / 危险红线）。
 *
 * 学生端「预习详情」、教室专用端大屏、实验室专用端的教师任务详情看到的是同一份
 * 内容，所以抽成一个组件：改动判定口径只改这一处，三处展示不会走样。
 * 只负责渲染，不含任何操作按钮 —— 由调用方决定「进入实验」「关闭」放哪里。
 */
import { Markdown } from '@/components/Markdown'
import { Badge } from '@/components/ui'
import type { Checkpoint, Equipment, Experiment } from '@/lib/types'

const DANGER_LABEL: Record<string, string> = { low: '低', medium: '中', high: '高', critical: '严重' }

function dangerTone(level: string): string {
  return level === 'critical' ? 'danger' : level === 'high' ? 'warn' : 'info'
}

export function ExperimentContent({ exp }: { exp: Experiment }) {
  return (
    <div className="space-y-5">
      <section>
        <h4 className="section-title mb-2">实验简介</h4>
        {exp.description ? (
          <Markdown text={exp.description} />
        ) : (
          <p className="text-sm text-slate-500">老师还没有填写实验简介。</p>
        )}
      </section>

      {exp.procedure && (
        <section>
          <h4 className="section-title mb-2">实验步骤</h4>
          <Markdown text={exp.procedure} />
        </section>
      )}

      {(exp.equipment?.length ?? 0) > 0 && (
        <section>
          <h4 className="section-title mb-2">实验器材</h4>
          <ul className="space-y-1.5">
            {(exp.equipment ?? []).map((it: Equipment, i: number) => (
              <li key={it.id || i} className="panel flex flex-wrap items-baseline gap-x-2 gap-y-0.5 p-3">
                <span className="text-sm font-medium text-slate-900">{it.name}</span>
                {it.spec && <span className="text-xs text-slate-500">{it.spec}</span>}
                {it.quantity && <span className="num text-xs text-slate-600">× {it.quantity}</span>}
                {it.note && <span className="text-xs text-slate-500">{it.note}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section>
        <h4 className="section-title mb-2">查验点</h4>
        {exp.checkpoints.length === 0 ? (
          <p className="text-sm text-slate-500">这个实验还没有设置查验点。</p>
        ) : (
          <ol className="space-y-2">
            {exp.checkpoints.map((c: Checkpoint, i: number) => (
              <li key={c.id || i} className="panel p-3.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="num grid size-5 shrink-0 place-items-center rounded-full bg-white text-[0.6875rem] font-semibold text-slate-600 ring-1 ring-ink-600">
                    {i + 1}
                  </span>
                  <span className="text-sm font-medium text-slate-900">{c.name}</span>
                  {c.danger && c.danger !== 'low' && (
                    <Badge tone={dangerTone(c.danger)}>{DANGER_LABEL[c.danger] ?? c.danger}</Badge>
                  )}
                  {c.category && <span className="text-xs text-slate-500">{c.category}</span>}
                </div>
                {c.criteria && (
                  <p className="mt-1.5 text-[0.8125rem] leading-relaxed text-slate-600">判定标准 · {c.criteria}</p>
                )}
                {c.desc && <p className="mt-1 text-[0.8125rem] leading-relaxed text-slate-500">{c.desc}</p>}
                {c.advice && <p className="mt-1 text-[0.8125rem] leading-relaxed text-brand-500">提示 · {c.advice}</p>}
              </li>
            ))}
          </ol>
        )}
      </section>

      {exp.danger_rules.length > 0 && (
        <section>
          <h4 className="section-title mb-2">危险红线</h4>
          <ul className="space-y-1.5">
            {exp.danger_rules.map((r, i) => (
              <li
                key={`${r.name}-${i}`}
                className="note note-danger flex flex-wrap items-start gap-2 text-[0.8125rem]"
              >
                <Badge tone={r.severity === 'critical' ? 'danger' : 'warn'}>
                  {DANGER_LABEL[r.severity] ?? r.severity}
                </Badge>
                <span className="font-medium text-slate-800">{r.name}</span>
                <span className="min-w-0 text-slate-500">{r.desc}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}
