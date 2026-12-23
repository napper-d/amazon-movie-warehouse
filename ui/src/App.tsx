import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import { ParamForm } from './components/ParamForm'
import { ResultTable } from './components/ResultTable'
import { Sidebar } from './components/Sidebar'
import { TimingPanel } from './components/TimingPanel'
import { QUERIES } from './data/queries'
import { seriesDetail } from './data/series'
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

interface EngineRun {
  status: 'ok' | 'error' | 'unsupported' | 'not_connected'
  rows?: Row[]
  row_count?: number
  engine_ms?: number
  engine_version?: string
  reason?: string
}

type RunResults = Partial<Record<Engine, EngineRun>>

interface QueryResult {
  rows: Row[]
  timings: TimingMap
  ranAt: string | null
  engines: RunResults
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

interface CachedRun {
  result: QueryResult
  params: ParamValues
  engine: Engine
}

interface HealthEngine {
  status: string
  detail: string
}

interface Health {
  dataset_version: string
  engines: Partial<Record<Engine, HealthEngine>>
}

const EMPTY_TIMINGS: TimingMap = {
  relational: null,
  distributed: null,
  graph: null,
}

const RUNS = 5
const WARMUP_RUNS = 1

function median(values: number[]): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 === 1
    ? sorted[middle]
    : (sorted[middle - 1] + sorted[middle]) / 2
}

function medianTimings(samples: Record<Engine, number[]>): TimingMap {
  const timings: TimingMap = { ...EMPTY_TIMINGS }
  for (const engine of ENGINES) {
    const value = median(samples[engine.key])
    timings[engine.key] = value === null ? null : Math.round(value)
  }
  return timings
}

function fastestFromTimings(timings: TimingMap): { engine: Engine; ms: number } | null {
  let best: { engine: Engine; ms: number } | null = null
  for (const engine of ENGINES) {
    const ms = timings[engine.key]
    if (ms === null) continue
    if (best === null || ms < best.ms) best = { engine: engine.key, ms }
  }
  return best
}

function defaultParams(query: QueryDef): ParamValues {
  return Object.fromEntries(
    query.params.map((param) => [param.key, param.defaultValue]),
  )
}

/** 空的下拉框按契约传 null，空数字直接省略，交给后端用默认值。 */
function normalizeParams(query: QueryDef, values: ParamValues): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  for (const param of query.params) {
    const value = values[param.key]
    if (value === '' || value === undefined) {
      if (param.type === 'select') payload[param.key] = null
      continue
    }
    payload[param.key] = value
  }
  return payload
}

function fastestOf(engines: RunResults): { engine: Engine; ms: number } | null {
  let best: { engine: Engine; ms: number } | null = null
  for (const engine of ENGINES) {
    const run = engines[engine.key]
    if (run?.status !== 'ok' || run.engine_ms === undefined) continue
    if (best === null || run.engine_ms < best.ms) {
      best = { engine: engine.key, ms: Math.round(run.engine_ms) }
    }
  }
  return best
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
  const [result, setResult] = useState<QueryResult>({
    rows: [],
    timings: EMPTY_TIMINGS,
    ranAt: null,
    engines: {},
  })
  const [activeEngine, setActiveEngine] = useState<Engine>('relational')
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState<{ round: number; total: number; warmup?: boolean } | null>(null)
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [sqlOpen, setSqlOpen] = useState(true)
  const [copied, setCopied] = useState(false)
  const [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState<string | null>(null)

  const copyTimerRef = useRef<number | null>(null)
  const requestRef = useRef(0)
  const bootstrappedRef = useRef(false)
  // 每个查询只保留最近一次手动/首次运行的结果；切回时直接复用，不重新请求。
  const cacheRef = useRef<Map<string, CachedRun>>(new Map())

  const query = useMemo(
    () => QUERIES.find((item) => item.id === selectedId) ?? QUERIES[0],
    [selectedId],
  )

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
    }
  }, [])

  const fastest = useMemo(() => fastestFromTimings(result.timings), [result.timings])

  // 所有引擎都没返回数据时，把失败原因展示出来，避免只显示“没有结果”。
  const failureHint = useMemo(() => {
    if (result.rows.length > 0) return undefined
    const reasons = ENGINES.map((engine) => result.engines[engine.key])
      .filter((run) => run?.status === 'error' && run.reason)
      .map((run) => run?.reason as string)
    return reasons.length > 0 ? reasons.join('；') : undefined
  }, [result.engines, result.rows.length])

  const connectedCount = useMemo(() => {
    if (!health) return 0
    return Object.values(health.engines).filter(
      (engine) => engine?.status === 'connected' || engine?.status === 'configured',
    ).length
  }, [health])

  const activeEngineMeta =
    ENGINES.find((engine) => engine.key === activeEngine) ?? ENGINES[0]
  const sqlLanguage = query.sql.trimStart().startsWith('MATCH') ? 'Cypher' : 'SQL'

  const runQuery = useCallback(async (target: QueryDef, rawValues: ParamValues) => {
    const seq = requestRef.current + 1
    requestRef.current = seq
    setRunning(true)
    setProgress({ round: 0, total: RUNS })
    setError(null)
    // 新查询开始后先清空旧结果，避免把上一次查询的耗时/行数误当成当前查询。
    setResult({
      rows: [],
      timings: EMPTY_TIMINGS,
      ranAt: null,
      engines: {},
    })

    const samples: Record<Engine, number[]> = {
      relational: [],
      distributed: [],
      graph: [],
    }
    let lastEngines: RunResults = {}
    let lastRows: Row[] = []
    let displayEngine: Engine = 'relational'

    try {
      const requestRun = async (): Promise<RunResults | null> => {
        const response = await fetch('/api/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            query_id: target.id,
            params: normalizeParams(target, rawValues),
          }),
        })
        const payload = await response.json()
        if (seq !== requestRef.current) return null
        if (!response.ok || payload.ok === false) {
          throw new Error(payload.error ?? `HTTP ${response.status}`)
        }
        return payload.engines as RunResults
      }

      // 预热：执行但不计入中位数，让适配器、数据库缓存和 Spark 会话先热起来。
      setProgress({ round: 0, total: RUNS, warmup: true })
      for (let warmup = 1; warmup <= WARMUP_RUNS; warmup += 1) {
        const engines = await requestRun()
        if (!engines) return
      }

      for (let round = 1; round <= RUNS; round += 1) {
        setProgress({ round, total: RUNS, warmup: false })
        const engines = await requestRun()
        if (!engines) return

        for (const engine of ENGINES) {
          const run = engines[engine.key]
          if (run?.status === 'ok' && typeof run.engine_ms === 'number') {
            samples[engine.key].push(run.engine_ms)
          }
        }

        if (round === 1) {
          const fastestRun = fastestOf(engines)
          displayEngine = engines.relational?.status === 'ok'
            ? 'relational'
            : fastestRun?.engine ?? 'relational'
          setActiveEngine(displayEngine)
        }

        lastEngines = engines
        lastRows = engines[displayEngine]?.rows ?? lastRows
        setProgress({ round, total: RUNS, warmup: false })
        // 每跑完一轮就刷新页面上的中位数，最终结果在循环结束后写入缓存。
        setResult({
          rows: lastRows,
          timings: medianTimings(samples),
          ranAt: timeLabel(),
          engines,
        })
      }

      const finalResult: QueryResult = {
        rows: lastRows,
        timings: medianTimings(samples),
        ranAt: timeLabel(),
        engines: lastEngines,
      }
      setResult(finalResult)
      cacheRef.current.set(target.id, {
        result: finalResult,
        params: { ...rawValues },
        engine: displayEngine,
      })

      const fastestRun = fastestFromTimings(finalResult.timings)
      if (fastestRun) {
        setHistory((previous) =>
          [
            {
              key: `run-${Date.now()}`,
              queryId: target.id,
              title: target.title,
              engine: fastestRun.engine,
              ms: fastestRun.ms,
              rows: lastRows.length,
              at: timeLabel(),
            },
            ...previous,
          ].slice(0, 6),
        )
      }
    } catch (exc) {
      if (seq !== requestRef.current) return
      setError(exc instanceof Error ? exc.message : String(exc))
      setResult({
        rows: [],
        timings: EMPTY_TIMINGS,
        ranAt: null,
        engines: {},
      })
    } finally {
      if (seq === requestRef.current) {
        setRunning(false)
        setProgress(null)
      }
    }
  }, [])

  const refreshHealth = useCallback(async () => {
    try {
      const response = await fetch('/api/health')
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setHealth((await response.json()) as Health)
    } catch {
      setHealth(null)
    }
  }, [])

  useEffect(() => {
    // StrictMode 下 effect 会执行两次；只让首次挂载真正发起请求。
    if (bootstrappedRef.current) return
    bootstrappedRef.current = true
    void refreshHealth()
    void runQuery(QUERIES[0], defaultParams(QUERIES[0]))
  }, [refreshHealth, runQuery])

  function handleSelectQuery(id: string) {
    if (id === selectedId) return
    const next = QUERIES.find((item) => item.id === id) ?? QUERIES[0]
    setSelectedId(next.id)
    setCopied(false)
    setError(null)

    const cached = cacheRef.current.get(next.id)
    if (cached) {
      // 已经运行过：恢复当时的参数和结果，只有手动“运行查询”才会更新。
      // 同时让仍在途的请求失效，避免它稍后覆盖缓存结果。
      requestRef.current += 1
      setRunning(false)
      setValues(cached.params)
      setResult(cached.result)
      setActiveEngine(cached.engine)
      return
    }

    const defaults = defaultParams(next)
    setValues(defaults)
    setActiveEngine('relational')
    void runQuery(next, defaults)
  }

  function handleParamChange(key: string, value: string | number | boolean) {
    setValues((previous) => ({ ...previous, [key]: value }))
  }

  function handleReset() {
    setValues(defaultParams(query))
  }

  function handleRun() {
    if (running) return
    void runQuery(query, values)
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
        online={health !== null}
        datasetVersion={health?.dataset_version}
      />

      <main className="main">
        <header className="topbar">
          <div className="topbar-path">
            <span>查询工作台</span>
            <span className="topbar-sep">/</span>
            <strong>{query.category}</strong>
          </div>
          <div className="topbar-actions">
            <span className={`status-pill ${health ? '' : 'status-offline'}`}>
              <i />
              {health ? '实时数据' : '后端未连接'}
            </span>
            <span className="dataset-pill">
              dataset {health?.dataset_version ?? '未连接'}
            </span>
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
                  {health ? `${connectedCount}/3 引擎已连接` : '桥接服务未启动'}
                </span>
                <span>
                  {running
                    ? progress?.warmup
                      ? '预热中…'
                      : `查询中… ${progress?.round ?? 0}/${progress?.total ?? RUNS}`
                    : `结果 ${result.rows.length} 行`}
                </span>
                <span>
                  {running
                    ? progress?.warmup
                      ? '预热 1 次（不计入中位数）'
                      : `预热完成 · 正式 ${RUNS} 次取中位数，已完成 ${progress?.round ?? 0} 次`
                    : result.ranAt
                      ? `运行于 ${result.ranAt}`
                      : '尚未运行'}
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
                  {fastest
                    ? `${ENGINES.find((item) => item.key === fastest.engine)?.label} · ${fastest.ms} ms`
                    : '—'}
                </strong>
              </div>
              <div className="hero-stat">
                <span>结果行数</span>
                <strong>{result.rows.length.toLocaleString('zh-CN')}</strong>
              </div>
            </div>
          </section>

          {error ? (
            <div className="panel error-banner">
              <strong>查询失败：</strong> {error}
            </div>
          ) : null}

          <ParamForm
            query={query}
            values={values}
            running={running}
            progress={progress}
            onChange={handleParamChange}
            onRun={handleRun}
            onReset={handleReset}
          />

          <div className="workspace-stack">
            <TimingPanel
              timings={result.timings}
              engines={result.engines}
              active={activeEngine}
              rowCount={result.rows.length}
              running={running}
              progress={progress}
              onSelect={setActiveEngine}
            />
            <ResultTable
              key={query.id}
              columns={query.columns}
              rows={result.rows}
              engineLabel={activeEngineMeta.label}
              running={running && result.rows.length === 0}
              hint={failureHint}
              detail={query.id === 'B14' ? seriesDetail : undefined}
              detailLabel="商品版本"
            />
          </div>

          <section className="panel sql-panel">
            <div className="panel-head">
              <div>
                <h2 className="panel-title">查询定义</h2>
                <p className="panel-sub">
                  参考实现 · {sqlLanguage} · 实际执行由各引擎适配器完成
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
                <p className="panel-sub">当前会话 · 实时记录</p>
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
                  {history.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="empty-cell">
                        还没有运行记录
                      </td>
                    </tr>
                  ) : (
                    history.map((entry) => {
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
                    })
                  )}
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
