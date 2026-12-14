export type Engine = 'relational' | 'distributed' | 'graph'

export type QueryProfile = 'scan' | 'relation' | 'point'

export interface QueryParam {
  key: string
  label: string
  type: 'number' | 'text' | 'select' | 'boolean'
  defaultValue: string | number | boolean
  options?: Array<{ value: string; label: string }>
  hint?: string
}

export interface Column {
  key: string
  label: string
  align?: 'left' | 'right'
  format?: 'integer' | 'decimal' | 'percent' | 'text' | 'year'
  /** 固定列宽（px）；设置后表格改用 fixed 布局，未设置宽度的列平分剩余空间。 */
  width?: number
  /** 按列宽截断文本（fixed 布局下使用），悬停看完整内容。 */
  clip?: boolean
  /** 截断时最多显示几行，默认 1 行；设为 2 可让长标题换行后再省略。 */
  lines?: number
  /** 超长文本的最大宽度（px）；自动布局下使用，悬停看完整内容。 */
  maxWidth?: number
}

export type CellValue = string | number | null

export type Row = Record<string, CellValue>

export interface QueryDef {
  id: string
  category: string
  title: string
  description: string
  params: QueryParam[]
  columns: Column[]
  sql: string
  profile: QueryProfile
}

export type ParamValues = Record<string, string | number | boolean>

export type TimingMap = Record<Engine, number | null>

export interface EngineMeta {
  key: Engine
  label: string
  short: string
  color: string
}

export const ENGINES: EngineMeta[] = [
  { key: 'relational', label: '关系型', short: 'PostgreSQL', color: '#4f46e5' },
  { key: 'distributed', label: '分布式', short: 'Hive / Spark', color: '#0ea5e9' },
  { key: 'graph', label: '图', short: 'Neo4j', color: '#10b981' },
]
