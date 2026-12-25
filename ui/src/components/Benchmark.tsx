import { useRef, useState } from 'react'
import { ENGINES } from '../types'
import type { Row } from '../types'
import { QUERIES } from '../data/queries'
import { download, compare } from '../analysis'

export function Benchmark({ current, core }: { current: string; core: string[] }) {
  const [scope, setScope] = useState('core')
  const [warm, setWarm] = useState(1)
  const [repeat, setRepeat] = useState(3)
  const [rows, setRows] = useState<Row[]>([])
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const controller = useRef<AbortController | null>(null)
  async function run() {
    const abort = new AbortController()
    controller.current = abort
    setRows([])
    setBusy(true)
    try {
      const tasks = QUERIES.filter(
        (q) => scope === 'all' || (scope === 'core' ? core.includes(q.id) : q.id === current),
      )
      for (const q of tasks) {
        const params = Object.fromEntries(
          q.params.map((p) => [
            p.key,
            p.defaultValue === '' && p.type === 'select' ? null : p.defaultValue,
          ]),
        )
        const record: Row = {
          查询: q.id,
          名称: q.title,
          参数: JSON.stringify(params),
          预热: warm,
          轮数: repeat,
        }
        const samples: number[][] = [[], [], []]
        let check = ''
        for (let i = 0; i < warm + repeat; i++) {
          setStatus(
            q.id +
              ' · ' +
              (i < warm ? '预热 ' + (i + 1) + '/' + warm : '测试 ' + (i + 1 - warm) + '/' + repeat),
          )
          const res = await fetch('/api/run', {
            method: 'POST',
            signal: abort.signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query_id: q.id, params }),
          })
          const data = await res.json()
          if (!res.ok) throw Error(data.error)
          const result = compare(data.engines)
          if (!check || check.startsWith('三库一致')) check = result
          ENGINES.forEach((e, j) => {
            const run = data.engines[e.key]
            if (run?.status !== 'ok') record[e.label + '异常'] = run?.reason ?? '未返回'
            else if (i >= warm) samples[j].push(run.engine_ms)
          })
        }
        ENGINES.forEach((e, j) => {
          const sorted = [...samples[j]].sort((a, b) => a - b)
          const mid = Math.floor(repeat / 2)
          record[e.label] =
            sorted.length !== repeat
              ? null
              : (sorted[mid] + sorted[Math.floor((repeat - 1) / 2)]) / 2
          record[e.label + '样本'] = samples[j].join(' / ')
        })
        const valid = ENGINES.filter((e) => typeof record[e.label] === 'number')
        if (valid.length === ENGINES.length && check.startsWith('三库一致'))
          record.最快 = valid.sort(
            (a, b) => Number(record[a.label]) - Number(record[b.label]),
          )[0].label
        record.校验 = check
        setRows((old) => [...old, record])
      }
      setStatus('测试完成')
    } catch (e) {
      setStatus(abort.signal.aborted ? '已停止后续测试，当前引擎请求可能仍在执行' : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="panel insight">
      <h2 className="panel-title">批量性能测试</h2>
      <p>
        使用各查询默认参数，逐条执行，每轮三库并发。预热不计入中位数，原始样本可导出。各库可能使用预聚合或预计算关系。
      </p>
      <div className="tools">
        <select disabled={busy} value={scope} onChange={(e) => setScope(e.target.value)}>
          <option value="core">核心 {core.length} 项</option>
          <option value="current">{current} 默认参数</option>
          <option value="all">全部 {QUERIES.length} 项</option>
        </select>
        预热
        <select disabled={busy} value={warm} onChange={(e) => setWarm(+e.target.value)}>
          {[0, 1, 2].map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
        正式
        <select disabled={busy} value={repeat} onChange={(e) => setRepeat(+e.target.value)}>
          {[1, 3, 5, 10].map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
        {busy ? (
          <button onClick={() => controller.current?.abort()}>停止测试</button>
        ) : (
          <button disabled={scope === 'core' && !core.length} onClick={run}>
            开始测试
          </button>
        )}
        {rows.length > 0 && (
          <button onClick={() => download(rows, '三库基准测试')}>导出 CSV</button>
        )}
        {status}
      </div>
      {rows.length > 0 && (
        <div className="table-wrap">
          <table className="result-table">
            <thead>
              <tr>
                {['查询', '关系型', '分布式', '图', '最快', '校验'].map((k) => (
                  <th key={k}>{k}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={String(row.查询)}>
                  <td>
                    {row.查询} {row.名称}
                  </td>
                  {ENGINES.map((e) => (
                    <td key={e.key} title={String(row[e.label + '异常'] ?? row[e.label + '样本'])}>
                      {row[e.label] == null ? (
                        '失败'
                      ) : (
                        <>
                          <div>{row[e.label]} ms</div>
                          <div className="batch-track">
                            <i
                              style={{
                                background: e.color,
                                width:
                                  (100 * Number(row[e.label])) /
                                    Math.max(
                                      0.001,
                                      ...ENGINES.map((x) => Number(row[x.label]) || 0),
                                    ) +
                                  '%',
                              }}
                            />
                          </div>
                        </>
                      )}
                    </td>
                  ))}
                  <td>{row.最快 ?? '—'}</td>
                  <td>{row.校验}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
