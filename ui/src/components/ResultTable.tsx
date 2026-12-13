import type { CellValue, Column, Row } from '../types'

interface ResultTableProps {
  columns: Column[]
  rows: Row[]
  engineLabel: string
  running: boolean
  hint?: string
}

function formatCell(value: CellValue, column: Column): string {
  if (value === null || value === undefined) return '—'
  if (column.format === 'year') return String(value)
  if (column.format === 'integer' && typeof value === 'number') return value.toLocaleString('zh-CN')
  if (column.format === 'decimal' && typeof value === 'number') return value.toFixed(2)
  if (column.format === 'percent' && typeof value === 'number') return `${(value * 100).toFixed(2)}%`
  return String(value)
}

export function ResultTable({ columns, rows, engineLabel, running, hint }: ResultTableProps) {
  return (
    <section className="panel results-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">查询结果</h2>
          <p className="panel-sub">
            {running
              ? '正在执行当前查询…'
              : `当前展示：${engineLabel} · ${rows.length} 行`}
          </p>
        </div>
        <span className="result-badge">
          {running ? '查询中' : rows.length > 0 ? '实时结果' : '无结果'}
        </span>
      </div>

      {running ? (
        <div className="empty">正在查询，等待各引擎返回…</div>
      ) : rows.length === 0 ? (
        <div className="empty">
          <p>没有结果</p>
          {hint ? <p className="empty-hint">{hint}</p> : null}
        </div>
      ) : (
        <div className="table-wrap">
          <table className="result-table">
            <thead>
              <tr>
                {columns.map((column) => (
                  <th key={column.key} className={column.align === 'right' ? 'num' : undefined}>
                    {column.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={index}>
                  {columns.map((column) => (
                    <td key={column.key} className={column.align === 'right' ? 'num' : undefined}>
                      {formatCell(row[column.key], column)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
