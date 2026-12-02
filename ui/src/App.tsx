import { useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import { ParamForm } from './components/ParamForm'
import { ResultTable } from './components/ResultTable'
import { Sidebar } from './components/Sidebar'
import { TimingPanel } from './components/TimingPanel'
import { QUERIES } from './data/queries'
import type {
  Engine,
  ParamValues,
  QueryDef,
  QueryProfile,
  Row,
  TimingMap,
} from './types'
import { ENGINES } from './types'

const PROFILE_LABEL: Record<QueryProfile, string> = {
  scan: '扫描聚合',
  relation: '多跳关系',
  point: '点查',
}

interface QueryResult {
  rows: Row[]
  timings: TimingMap
  ranAt: string | null
}

interface HistoryEntry {
  key: string
  queryId: string
  title: string
  engine: Engine
  ms: number
  rows: number
  at: string
}

const SEED_HISTORY: HistoryEntry[] = [
  {
    key: 'seed-1',
    queryId: 'B09',
    title: '演员—演员合作 TopN',
    engine: 'graph',
    ms: 712,
    rows: 10,
    at: '14:32:08',
  },
  {
    key: 'seed-2',
    queryId: 'B11',
    title: '高分电影 TopN',
    engine: 'relational',
    ms: 486,
    rows: 10,
    at: '14:28:41',
  },
  {
    key: 'seed-3',
    queryId: 'S02',
    title: '类型内演员组合',
    engine: 'graph',
    ms: 338,
    rows: 10,
    at: '14:21:17',
  },
]

function defaultParams(query: QueryDef): ParamValues {
  return Object.fromEntries(
    query.params.map((param) => [param.key, param.defaultValue]),
  )
}

function asNumber(value: string | number | boolean | undefined): number {
  if (typeof value === 'number') return value
  if (typeof value === 'string' && value.trim() !== '') return Number(value)
  return Number.NaN
}

function buildRows(query: QueryDef, values: ParamValues): Row[] {
  let rows = query.rows

  if (query.id === 'B03') {
    const year = asNumber(values.year) || 2024
    if (values.granularity === 'quarter') {
      const quarters = [0, 1, 2, 3].map((index) =>
        query.rows
          .slice(index * 3, index * 3 + 3)
          .reduce((sum, row) => sum + Number(row.review_count ?? 0), 0),
      )
      return quarters.map((count, index) => ({
        period: `${year}-Q${index + 1}`,
        review_count: count,
      }))
    }
    return query.rows.map((row) => ({
      ...row,
      period: `${year}-${String(row.period).slice(5)}`,
    }))
  }

  if (query.id === 'B01' || query.id === 'B02' || query.id === 'B12') {
    const from = asNumber(values.year_from)
    const to = asNumber(values.year_to)
    rows = rows.filter((row) => {
      const year = Number(row.year)
      return (
        (!Number.isFinite(from) || year >= from) &&
        (!Number.isFinite(to) || year <= to)
      )
    })
  }

  if (query.id === 'B05') {
    rows = rows.slice(0, Math.max(1, asNumber(values.limit) || 10))
  }

  if (query.id === 'B08' && values.genre_id) {
    rows = rows.filter((row) => row.genre_id === values.genre_id)
  }

  if (query.id === 'B09' || query.id === 'B10') {
    const min = asNumber(values.min_collaborations)
    const top = asNumber(values.top_n)
    rows = rows.filter(
      (row) =>
        !Number.isFinite(min) || Number(row.collaboration_count) >= min,
    )
    if (Number.isFinite(top)) rows = rows.slice(0, Math.max(1, top))
  }

  if (query.id === 'B11') {
    const minReviews = asNumber(values.min_reviews)
    const minRating = asNumber(values.min_rating)
    const top = asNumber(values.top_n)
    rows = rows.filter(
      (row) =>
        (!Number.isFinite(minReviews) ||
          Number(row.review_count) >= minReviews) &&
        (!Number.isFinite(minRating) || Number(row.avg_rating) >= minRating),
    )
    if (Number.isFinite(top)) rows = rows.slice(0, Math.max(1, top))
  }

  if (query.id === 'S02') {
    const top = asNumber(values.top_n)
    if (Number.isFinite(top)) rows = rows.slice(0, Math.max(1, top))
  }

  return rows
}

function createTimings(query: QueryDef, runIndex: number): TimingMap {
  const profileFactor: Record<QueryProfile, Record<Engine, number>> = {
    scan: { relational: 1, distributed: 0.82, graph: 1.55 },
    relation: { relational: 1, distributed: 1.38, graph: 0.56 },
    point: { relational: 1, distributed: 1.52, graph: 0.72 },
  }

  const timings = {} as TimingMap
  ENGINES.forEach((engine, index) => {
    const jitter = 0.96 + ((runIndex * 7 + index * 5) % 11) / 100
    timings[engine.key] = Math.max(
      8,
      Math.round(query.baseMs * profileFactor[query.profile][engine.key] * jitter),
    )
  })
  return timings
}

function makeResult(query: QueryDef): QueryResult {
  return {
    rows: buildRows(query, defaultParams(query)),
    timings: createTimings(query, 0),
    ranAt: null,
  }
}

function timeLabel(): string {
  return new Date().toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

function App() {
  const [selectedId, setSelectedId] = useState(QUERIES[0].id)
  const [values, setValues] = useState<ParamValues>(() =>
    defaultParams(QUERIES[0]),
  )
  const [result, setResult] = useState<QueryResult>(() => makeResult(QUERIES[0]))
  const [activeEngine, setActiveEngine] = useState<Engine>('relational')
  const [running, setRunning] = useState(false)
  const [history, setHistory] = useState<HistoryEntry[]>(SEED_HISTORY)
  const [sqlOpen, setSqlOpen] = useState(true)
  const [copied, setCopied] = useState(false)

  const timerRef = useRef<number | null>(null)
  const copyTimerRef = useRef<number | null>(null)
  const runIndexRef = useRef(0)

  const query = useMemo(
    () => QUERIES.find((item) => item.id === selectedId) ?? QUERIES[0],
    [selectedId],
  )

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    }
  }, [])

  const fastest = useMemo(
    () =>
      ENGINES.reduce(
        (best, engine) =>
          result.timings[engine.key] < result.timings[best.key] ? engine : best,
        ENGINES[0],
      ),
    [result.timings],
  )

  const activeEngineMeta =
    ENGINES.find((engine) => engine.key === activeEngine) ?? ENGINES[0]
  const sqlLanguage = query.sql.trimStart().startsWith('MATCH') ? 'Cypher' : 'SQL'

  function handleSelectQuery(id: string) {
    const next = QUERIES.find((item) => item.id === id) ?? QUERIES[0]
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
    setSelectedId(next.id)
    setValues(defaultParams(next))
    setResult(makeResult(next))
    setRunning(false)
    setActiveEngine('relational')
    setCopied(false)
  }

  function handleParamChange(key: string, value: string | number | boolean) {
    setValues((previous) => ({ ...previous, [key]: value }))
  }

  function handleReset() {
    setValues(defaultParams(query))
  }

  function handleRun() {
    if (running) return
    setRunning(true)
    const runIndex = runIndexRef.current + 1
    runIndexRef.current = runIndex
    const snapshot = { query, values: { ...values } }

    timerRef.current = window.setTimeout(() => {
      const rows = buildRows(snapshot.query, snapshot.values)
      const timings = createTimings(snapshot.query, runIndex)
      const fastestEngine = ENGINES.reduce(
        (best, engine) =>
          timings[engine.key] < timings[best.key] ? engine : best,
        ENGINES[0],
      )
      setResult({ rows, timings, ranAt: timeLabel() })
      setActiveEngine('relational')
      setRunning(false)
      setHistory((previous) =>
        [
          {
            key: `run-${Date.now()}`,
            queryId: snapshot.query.id,
            title: snapshot.query.title,
            engine: fastestEngine.key,
            ms: timings[fastestEngine.key],
            rows: rows.length,
            at: timeLabel(),
          },
          ...previous,
        ].slice(0, 6),
      )
      timerRef.current = null
    }, 620)
  }

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(query.sql)
      setCopied(true)
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current)
      }
      copyTimerRef.current = window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false)
    }
  }

  return (
    <div className="app-shell">
      <Sidebar
        queries={QUERIES}
        selectedId={selectedId}
        onSelect={handleSelectQuery}
      />

      <main className="main">
        <header className="topbar">
          <div className="topbar-path">
            <span>查询工作台</span>
            <span className="topbar-sep">/</span>
            <strong>{query.category}</strong>
          </div>
          <div className="topbar-actions">
            <span className="status-pill">
              <i />
              演示模式
            </span>
            <span className="dataset-pill">dataset v20261202</span>
          </div>
        </header>

        <div className="content">
          <section className="query-hero">
            <div className="query-hero-main">
              <div className="query-kicker">
                <span className="query-id">{query.id}</span>
                <span className="query-chip">{query.category}</span>
                <span className={`query-chip profile-${query.profile}`}>
                  {PROFILE_LABEL[query.profile]}
                </span>
                <span className="query-chip query-chip-muted">
                  {query.id.startsWith('B') ? '基准查询' : '展示查询'}
                </span>
              </div>
              <h1 className="query-title">{query.title}</h1>
              <p className="query-desc">{query.description}</p>
              <div className="hero-meta">
                <span>
                  <i className="meta-dot" />
                  三库适配器就绪
                </span>
                <span>结果 {result.rows.length} 行</span>
                <span>
                  {result.ranAt ? `运行于 ${result.ranAt}` : '示例结果 · 可点击运行'}
                </span>
              </div>
            </div>

            <div className="query-hero-side">
              <div className="hero-stat">
                <span>查询类别</span>
                <strong>{query.category}</strong>
              </div>
              <div className="hero-stat">
                <span>最快引擎</span>
                <strong>
                  {fastest.label} · {result.timings[fastest.key]} ms
                </strong>
              </div>
              <div className="hero-stat">
                <span>结果行数</span>
                <strong>{result.rows.length.toLocaleString('zh-CN')}</strong>
              </div>
            </div>
          </section>

          <ParamForm
            query={query}
            values={values}
            running={running}
            onChange={handleParamChange}
            onRun={handleRun}
            onReset={handleReset}
          />

          <div className="workspace-grid">
            <TimingPanel
              timings={result.timings}
              active={activeEngine}
              rowCount={result.rows.length}
              onSelect={setActiveEngine}
            />
            <ResultTable
              columns={query.columns}
              rows={result.rows}
              engineLabel={activeEngineMeta.label}
            />
          </div>

          <section className="panel sql-panel">
            <div className="panel-head">
              <div>
                <h2 className="panel-title">查询定义</h2>
                <p className="panel-sub">
                  参考实现 · {sqlLanguage} · 仅作展示，不连接后端
                </p>
              </div>
              <div className="form-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setSqlOpen((open) => !open)}
                >
                  {sqlOpen ? '收起' : '展开'}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={handleCopy}
                >
                  {copied ? '已复制' : '复制'}
                </button>
              </div>
            </div>
            {sqlOpen ? (
              <pre className="code-block">
                <code>{query.sql}</code>
              </pre>
            ) : null}
          </section>

          <section className="panel history-panel">
            <div className="panel-head">
              <div>
                <h2 className="panel-title">最近运行</h2>
                <p className="panel-sub">当前会话 · 演示记录</p>
              </div>
              <span className="history-count">{history.length} 条</span>
            </div>

            <div className="table-wrap">
              <table className="result-table history-table">
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>查询</th>
                    <th>名称</th>
                    <th>最快引擎</th>
                    <th className="num">耗时</th>
                    <th className="num">行数</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((entry) => {
                    const engine =
                      ENGINES.find((item) => item.key === entry.engine) ??
                      ENGINES[0]
                    return (
                      <tr key={entry.key}>
                        <td className="history-time">{entry.at}</td>
                        <td>
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => handleSelectQuery(entry.queryId)}
                          >
                            {entry.queryId}
                          </button>
                        </td>
                        <td>{entry.title}</td>
                        <td>
                          <span className="history-engine">
                            <i
                              className="history-dot"
                              style={{ background: engine.color }}
                            />
                            {engine.label}
                          </span>
                        </td>
                        <td className="num">{entry.ms} ms</td>
                        <td className="num">
                          {entry.rows.toLocaleString('zh-CN')}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </main>
    </div>
  )
}

export default App
