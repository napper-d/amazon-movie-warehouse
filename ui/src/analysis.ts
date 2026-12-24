import type { Engine, Row } from './types'
import { ENGINES } from './types'

type Runs = Partial<Record<Engine, { status: string; rows?: Row[] }>>
function normalize(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(normalize)
  if (v && typeof v === 'object')
    return Object.fromEntries(
      Object.entries(v)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, x]) => [k, normalize(x)]),
    )
  return v
}
function value(v: unknown) {
  if (typeof v === 'string' && /^[{[]/.test(v))
    try {
      return JSON.stringify(normalize(JSON.parse(v)))
    } catch {
      return v
    }
  return v
}
export function compare(runs: Runs) {
  if (ENGINES.some((e) => runs[e.key]?.status !== 'ok' || !runs[e.key]?.rows))
    return '未完成三库校验'
  const base = runs.relational!.rows!
  for (const engine of ENGINES.slice(1)) {
    const rows = runs[engine.key]!.rows!
    if (rows.length !== base.length)
      return engine.label + '与关系型行数不同 · ' + rows.length + ' / ' + base.length
    for (let i = 0; i < base.length; i++) {
      const a = base[i],
        b = rows[i]
      for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
        const x = value(a[key]),
          y = value(b[key])
        if (x === y || (typeof x === 'number' && typeof y === 'number' && Math.abs(x - y) <= 1e-6))
          continue
        return (
          engine.label +
          '与关系型第 ' +
          (i + 1) +
          ' 行 ' +
          key +
          ' 不同 · ' +
          String(y).slice(0, 50) +
          ' / ' +
          String(x).slice(0, 50)
        )
      }
    }
  }
  return '三库一致 · ' + base.length + ' 行'
}
export function download(rows: Row[], name: string, json = false) {
  const keys = Array.from(new Set(rows.flatMap((row) => Object.keys(row))))
  const quote = (v: unknown) => {
    let s = String(v ?? '')
    if (typeof v === 'string' && /^\s*[=+@-]/.test(s)) s = "'" + s
    return '"' + s.replaceAll('"', '""') + '"'
  }
  const content = json
    ? JSON.stringify(rows, null, 2)
    : '\ufeff' +
      [keys, ...rows.map((row) => keys.map((k) => row[k]))]
        .map((line) => line.map(quote).join(','))
        .join('\r\n')
  const a = document.createElement('a')
  a.href = URL.createObjectURL(
    new Blob([content], { type: json ? 'application/json' : 'text/csv;charset=utf-8' }),
  )
  a.download = name + (json ? '.json' : '.csv')
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
export function group(row: Row) {
  if (!row.tconst || !row.imdb_title_type) return '待核验'
  return row.imdb_title_type === 'movie' ? 'IMDb 电影' : '其他作品类型'
}

// Excel 2003 XML workbook. Keep untrusted review text in string cells, never formulas.
export function workbook(rows: Row[], name: string) {
  const keys = Array.from(new Set(rows.flatMap((row) => Object.keys(row))))
  const escape = (s: string) =>
    s
      .replace(/[^\t\n\r -\ud7ff\ue000-\ufffd\u{10000}-\u{10ffff}]/gu, '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
  const lines = [keys, ...rows.map((row) => keys.map((k) => row[k]))]
  const xml = lines
    .map(
      (line) =>
        '<Row>' +
        line
          .map(
            (v) =>
              '<Cell><Data ss:Type="' +
              (typeof v === 'number' ? 'Number' : 'String') +
              '">' +
              escape(String(v ?? '')) +
              '</Data></Cell>',
          )
          .join('') +
        '</Row>',
    )
    .join('')
  const doc =
    '<?xml version="1.0" encoding="UTF-8"?><?mso-application progid="Excel.Sheet"?><Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"><Worksheet ss:Name="Results"><Table>' +
    xml +
    '</Table></Worksheet></Workbook>'
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([doc], { type: 'application/vnd.ms-excel' }))
  a.download = name + '.xml'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
