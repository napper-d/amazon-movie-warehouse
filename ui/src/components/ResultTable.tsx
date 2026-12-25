import { Fragment, useState } from 'react'
import { download, workbook } from '../analysis'
import type { CellValue, Column, Row } from '../types'

export interface DetailItem {
  title: string
  meta: string[]
}

export interface RowDetail {
  items: DetailItem[]
  emptyText?: string
}

interface ResultTableProps {
  onJump: (id: string, key: string, value: string) => void
  queryId: string
  columns: Column[]
  rows: Row[]
  engineLabel: string
  running: boolean
  hint?: string
  /** 传入后每行左侧出现展开按钮，展开内容为该行的明细卡片。 */
  detail?: (row: Row) => RowDetail | null
  detailLabel?: string
}

function formatCell(value: CellValue, column: Column): string {
  if (value === null || value === undefined) return '—'
  if (column.format === 'year') return String(value)
  if (column.format === 'integer' && typeof value === 'number') return value.toLocaleString('zh-CN')
  if (column.format === 'decimal' && typeof value === 'number') return value.toFixed(2)
  if (column.format === 'percent' && typeof value === 'number')
    return `${(value * 100).toFixed(2)}%`
  return String(value)
}

function cellClass(column: Column): string | undefined {
  return column.align === 'right' ? 'num' : undefined
}

function cellContent(value: CellValue, column: Column) {
  const text = formatCell(value, column)
  if (column.clip) {
    const multiline = (column.lines ?? 1) > 1
    return (
      <span
        className={`cell-clip cell-clip-fill${multiline ? ' cell-clamp' : ''}`}
        style={multiline ? { WebkitLineClamp: column.lines } : undefined}
        title={text}
      >
        {text}
      </span>
    )
  }
  if (!column.maxWidth) return text
  return (
    <span className="cell-clip" style={{ maxWidth: column.maxWidth }} title={text}>
      {text}
    </span>
  )
}

export function ResultTable({
  onJump,
  queryId,
  columns,
  rows,
  engineLabel,
  running,
  hint,
  detail,
  detailLabel = '明细',
}: ResultTableProps) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const [page, setPage] = useState(0)
  const [full, setFull] = useState(false)
  const start = page * 25
  const hasDetail = Boolean(detail)
  const fixedLayout = columns.some((column) => column.width !== undefined)

  function toggle(index: number) {
    setExpanded((previous) => {
      const next = new Set(previous)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })
  }

  return (
    <section className={'panel results-panel' + (full ? ' expanded-table' : '')}>
      <div className="panel-head">
        <div>
          <h2 className="panel-title">查询结果</h2>
          <p className="panel-sub">
            {running ? '正在执行当前查询…' : `当前展示：${engineLabel} · ${rows.length} 行`}
          </p>
        </div>
        {rows.length > 0 && (
          <div className="tools">
            {rows.length > 25 && (
              <>
                <button disabled={!page} onClick={() => setPage(page - 1)}>
                  上一页
                </button>
                {page + 1} / {Math.ceil(rows.length / 25)}
                <button disabled={start + 25 >= rows.length} onClick={() => setPage(page + 1)}>
                  下一页
                </button>
              </>
            )}
            <button onClick={() => download(rows, queryId + engineLabel)}>CSV</button>
            <button title="Excel XML 工作簿" onClick={() => workbook(rows, queryId + engineLabel)}>
              Excel XML
            </button>
            <button onClick={() => download(rows, queryId + engineLabel, true)}>JSON</button>
            <button onClick={() => setFull(!full)}>{full ? '退出全屏' : '全屏'}</button>
          </div>
        )}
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
          <table
            className="result-table"
            style={fixedLayout ? { tableLayout: 'fixed' } : undefined}
          >
            <thead>
              <tr>
                {hasDetail ? <th className="expand-col" aria-label="展开明细" /> : null}
                {columns.map((column) => (
                  <th
                    key={column.key}
                    className={cellClass(column)}
                    style={column.width ? { width: column.width } : undefined}
                  >
                    {column.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.slice(start, start + 25).map((row, pos) => {
                const index = start + pos
                const rowDetail = detail?.(row) ?? null
                const open = rowDetail !== null && expanded.has(index)
                const itemCount = rowDetail?.items.length ?? 0
                return (
                  <Fragment key={index}>
                    <tr>
                      {hasDetail ? (
                        <td className="expand-cell">
                          {rowDetail ? (
                            <button
                              type="button"
                              className="expand-toggle"
                              aria-expanded={open}
                              aria-label={`${open ? '收起' : '展开'}${detailLabel}（${itemCount} 条）`}
                              title={`${open ? '收起' : '展开'}${detailLabel}（${itemCount} 条）`}
                              onClick={() => toggle(index)}
                            >
                              {open ? '▾' : '▸'}
                            </button>
                          ) : null}
                        </td>
                      ) : null}
                      {columns.map((column) => (
                        <td key={column.key} className={cellClass(column)}>
                          {column.key === 'display_title' && row.entity_id && queryId !== 'S01' ? (
                            <button
                              className="link-button"
                              onClick={() => onJump('S01', 'entity_id', String(row.entity_id))}
                            >
                              {cellContent(row[column.key], column)}
                            </button>
                          ) : /^(person[123]?|actor|director)_id$/.test(column.key) &&
                            row[column.key] ? (
                            <button
                              className="link-button"
                              onClick={() => onJump('P01', 'person_id', String(row[column.key]))}
                            >
                              {row[column.key]}
                            </button>
                          ) : (
                            cellContent(row[column.key], column)
                          )}
                        </td>
                      ))}
                    </tr>
                    {open && rowDetail ? (
                      <tr className="detail-row">
                        <td colSpan={columns.length + (hasDetail ? 1 : 0)}>
                          <div className="detail-block">
                            {itemCount === 0 ? (
                              <p className="detail-empty">
                                {rowDetail.emptyText ?? `没有${detailLabel}记录`}
                              </p>
                            ) : (
                              <div className="detail-cards">
                                {rowDetail.items.map((item, itemIndex) => (
                                  <div className="detail-card" key={itemIndex}>
                                    <div className="detail-card-title">{item.title}</div>
                                    <div className="detail-card-meta">
                                      {item.meta.map((value, metaIndex) => (
                                        <span
                                          key={metaIndex}
                                          className={metaIndex === 0 ? 'detail-tag' : undefined}
                                        >
                                          {metaIndex === 0 && /^[A-Z0-9]{10}$/.test(value) ? (
                                            <a
                                              href={'https://www.amazon.com/dp/' + value}
                                              target="_blank"
                                              rel="noreferrer"
                                            >
                                              {value}
                                            </a>
                                          ) : (
                                            value
                                          )}
                                        </span>
                                      ))}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
