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
  rows: Row[]
  sql: string
  baseMs: number
  profile: QueryProfile
}

export type ParamValues = Record<string, string | number | boolean>

export type TimingMap = Record<Engine, number>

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
