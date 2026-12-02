import type { CellValue, Column, Row } from '../types'

interface ResultTableProps {
  columns: Column[]
  rows: Row[]
  engineLabel: string
}

function formatCell(value: CellValue, column: Column): string {
  if (value === null || value === undefined) return '—'
  if (column.format === 'year') return String(value)
  if (column.format === 'integer' && typeof value === 'number') return value.toLocaleString('zh-CN')
  if (column.format === 'decimal' && typeof value === 'number') return value.toFixed(2)
  if (column.format === 'percent' && typeof value === 'number') return `${value.toFixed(2)}%`
  return String(value)
}

export function ResultTable({ columns, rows, engineLabel }: ResultTableProps) {
  return (
    <section className="panel results-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">查询结果</h2>
          <p className="panel-sub">
            当前展示：{engineLabel} · {rows.length} 行
          </p>
        </div>
        <span className="result-badge">演示数据</span>
      </div>

      {rows.length === 0 ? (
        <div className="empty">没有结果</div>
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
