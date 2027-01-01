/**
 * 数据查询封装：把各列表接口包成 react-query hook，统一缓存与失效键。
 *
 * 列表页（账号 / 学生 / 实验 / 实验室）共用这里的 hook，写操作后按 key invalidate。
 * 缓存键集中在 `keys` 工厂里，避免页面里手拼字符串导致对不上。
 */
import { useQuery } from '@tanstack/react-query'
import { api } from './api'
import type { Experiment, LabRoom, StudentRow, User } from './types'

const keys = {
  labs: (subject = '') => ['labs', subject],
  experiments: (grade = '', subject = '') => ['experiments', grade, subject],
  students: (params: string) => ['students', params],
  users: (params: string) => ['users', params],
}

type Paged<T> = { items: T[]; total: number }

/** 实验室列表（可按科目筛选） */
export function useLabs(subject = '') {
  return useQuery({
    queryKey: keys.labs(subject),
    queryFn: () =>
      api.get<{ items: LabRoom[] }>(
        `/api/labs${subject ? `?subject=${encodeURIComponent(subject)}` : ''}`,
      ),
  })
}

/** 实验库列表（可按年级、科目筛选） */
export function useExperiments(grade = '', subject = '') {
  return useQuery({
    queryKey: keys.experiments(grade, subject),
    queryFn: () => {
      const p = new URLSearchParams()
      if (grade) p.set('grade', grade)
      if (subject) p.set('subject', subject)
      const q = p.toString()
      return api.get<{ items: Experiment[] }>(`/api/teacher/experiments${q ? `?${q}` : ''}`)
    },
  })
}

/** 教师名下学生列表（参数为已拼好的查询串） */
export function useStudents(params: string) {
  return useQuery({
    queryKey: keys.students(params),
    queryFn: () => api.get<Paged<StudentRow>>(`/api/teacher/students?${params}`),
  })
}

/** 管理员账号列表（参数为已拼好的查询串） */
export function useUsers(params: string) {
  return useQuery({
    queryKey: keys.users(params),
    queryFn: () => api.get<Paged<User>>(`/api/admin/users?${params}`),
  })
}
