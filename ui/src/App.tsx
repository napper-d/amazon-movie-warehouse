import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import './workbench.css'
import { Benchmark } from './components/Benchmark'
import { Insights } from './components/Insights'
import { group, compare, download } from './analysis'
import { ParamForm } from './components/ParamForm'
import { ResultTable } from './components/ResultTable'
import { Sidebar } from './components/Sidebar'
import { TimingPanel } from './components/TimingPanel'
import { QUERIES } from './data/queries'
import { seriesDetail } from './data/series'
import type { Engine, ParamValues, QueryDef, QueryProfile, Row, TimingMap } from './types'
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
  samples?: Record<Engine, number[]>
  checks?: string[]
  params?: ParamValues
  rows: Row[]
  timings: TimingMap
  ranAt: string | null
  engines: RunResults
}

interface HistoryEntry {
  detail: string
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
  core: string[]
  source: { genres: Array<{ value: string; label: string }>; metadata: Record<string, string> }
  dataset_version: string
  engines: Partial<Record<Engine, HealthEngine>>
}

const EMPTY_TIMINGS: TimingMap = {
  relational: null,
  distributed: null,
  graph: null,
}


const RUNS = 1


function median(values: number[]): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 === 1 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

function medianTimings(samples: Record<Engine, number[]>): TimingMap {
  const timings: TimingMap = { ...EMPTY_TIMINGS }
  for (const engine of ENGINES) {
    const value = median(samples[engine.key])
    timings[engine.key] = value === null ? null : Number(value.toFixed(3))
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
  return Object.fromEntries(query.params.map((param) => [param.key, param.defaultValue]))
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
  const [values, setValues] = useState<ParamValues>(() => defaultParams(QUERIES[0]))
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
  const [sqlOpen, setSqlOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  const [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState<string | null>(null)

  const [batch, setBatch] = useState(false)
  const [filter, setFilter] = useState('全部')
  const [templates, setTemplates] = useState<Record<string, string>>({})
  const [variant, setVariant] = useState('')
  const abortRef = useRef<AbortController | null>(null)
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

  const activeEngineMeta = ENGINES.find((engine) => engine.key === activeEngine) ?? ENGINES[0]
  useEffect(() => {
    let alive = true
    fetch('/api/templates/' + selectedId)
      .then((r) => (r.ok ? r.json() : {}))
      .then((data) => {
        if (alive) setTemplates(data)
      })
      .catch(() => {
        if (alive) setTemplates({})
      })
    return () => {
      alive = false
    }
  }, [selectedId])
  const defaultTemplate =
    selectedId === 'B14' && activeEngine === 'graph' && templates.graph_titles
      ? 'graph_titles'
      : activeEngine
  const selectedTemplate = variant || defaultTemplate
  const sqlText = templates[selectedTemplate] ?? '暂未获取到引擎模板'
  const displayRows = result.engines[activeEngine]?.rows ?? []
  const rows =
    selectedId === 'B14' && filter !== '全部'
      ? displayRows.filter((row) => group(row) === filter)
      : displayRows
  const check =
    result.checks?.find((c) => !c.startsWith('三库一致')) ??
    result.checks?.at(-1) ??
    compare(result.engines)

  const fastest =
    !running && check.startsWith('三库一致') ? fastestFromTimings(result.timings) : null
  const runQuery = useCallback(async (target: QueryDef, rawValues: ParamValues, rounds = RUNS) => {
    abortRef.current?.abort()
    const abort = new AbortController()
    abortRef.current = abort
    setFilter('全部')
    setVariant('')
    const checks: string[] = []
    const invalid = target.params.find(
      (p) =>
        rawValues[p.key] === '' &&
        (p.type === 'number' || (p.type === 'text' && target.id !== 'A01')),
    )
    if (invalid) {
      requestRef.current++
      setRunning(false)
      setError('请填写' + invalid.label)
      setResult({ rows: [], timings: EMPTY_TIMINGS, ranAt: null, engines: {} })
      return
    }
    const seq = requestRef.current + 1
    requestRef.current = seq
    setRunning(true)
    setProgress({ round: 0, total: rounds })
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

      for (let round = 1; round <= rounds; round += 1) {

        const response = await fetch('/api/run', {
          method: 'POST',
          signal: abort.signal,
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
       
        const engines = payload.engines as RunResults
        checks.push(compare(engines))

        for (const engine of ENGINES) {
          const run = engines[engine.key]
          if (run?.status === 'ok' && typeof run.engine_ms === 'number') {
            samples[engine.key].push(run.engine_ms)
          }
        }

        if (round === 1 || engines[displayEngine]?.status !== 'ok') {
          // During a staged rollout, one engine can have matches while another
          // returns zero rows. Keep the discrepancy visible and show the matches.
          const matched = ENGINES.find(({ key }) =>
            engines[key]?.status === 'ok' && (engines[key]?.rows?.length ?? 0) > 0,
          )
          displayEngine = matched?.key ?? fastestOf(engines)?.engine ?? 'relational'
          setActiveEngine(displayEngine)
        }

        lastEngines = engines

        lastRows = engines[displayEngine]?.rows ?? []
        setProgress({ round, total: rounds })

        // 每跑完一轮就刷新页面上的中位数，最终结果在循环结束后写入缓存。
        setResult({
          rows: lastRows,
          timings: medianTimings(samples),
          ranAt: timeLabel(),
          engines,
        })
      }

      const timings = medianTimings(samples)
      for (const { key } of ENGINES) {
        if (samples[key].length !== rounds) {
          timings[key] = null
          if (lastEngines[key]?.status === 'ok')
            lastEngines[key] = { status: 'error', reason: '部分轮次失败，未参与排名' }
        }
      }
      const finalResult: QueryResult = {
        rows: lastRows,
        timings,
        ranAt: timeLabel(),
        engines: lastEngines,
        samples,
        checks,
        params: { ...rawValues },
      }
      setResult(finalResult)
      cacheRef.current.set(target.id, {
        result: finalResult,
        params: { ...rawValues },
        engine: displayEngine,
      })

      const fastestRun = checks.every((c) => c.startsWith('三库一致'))
        ? fastestFromTimings(finalResult.timings)
        : null
      if (fastestRun) {
        setHistory((previous) =>
          [
            {
              key: `run-${Date.now()}`,
              queryId: target.id,
              detail: JSON.stringify({ params: rawValues, ms: finalResult.timings, checks }),
              title: target.title,
              engine: fastestRun.engine,
              ms: fastestRun.ms,
              rows: lastRows.length,
              at: timeLabel(),
            },
            ...previous,
          ].slice(0, 30),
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

  function jump(id: string, key?: string, value?: string) {
    setBatch(false)
    const next = QUERIES.find((q) => q.id === id)!
    const params = defaultParams(next)
    if (key && value) params[key] = value
    if (selectedId !== id) setTemplates({})
    setSelectedId(id)
    setValues(params)
    void runQuery(next, params)
    window.scrollTo(0, 0)
  }
  function handleSelectQuery(id: string) {
    setBatch(false)
    window.scrollTo(0, 0)
    setFilter('全部')
    setVariant('')
    if (id === selectedId) return
    const next = QUERIES.find((item) => item.id === id) ?? QUERIES[0]
    setSelectedId(next.id)
    setCopied(false)
    setError(null)

    setTemplates({})
    const cached = cacheRef.current.get(next.id)
    if (cached) {
      // 已经运行过：恢复当时的参数和结果，只有手动“运行查询”才会更新。
      // 同时让仍在途的请求失效，避免它稍后覆盖缓存结果。
      abortRef.current?.abort()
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
      await navigator.clipboard.writeText(sqlText)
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
            <strong>{batch ? '批量性能测试' : query.category}</strong>
          </div>
          <div className="topbar-actions">
            <button
              className="btn btn-ghost btn-sm"
              aria-expanded={batch}
              onClick={() => {
                setBatch(!batch)
                window.scrollTo(0, 0)
              }}
            >
              {batch ? '返回当前查询' : '批量性能测试'}
            </button>
            <span className={`status-pill ${health ? '' : 'status-offline'}`}>
              <i />
              {health ? '实时数据' : '后端未连接'}
            </span>
            <span className="dataset-pill">dataset {health?.dataset_version ?? '未连接'}</span>
          </div>
        </header>

        <div className="content">

          <div hidden={!batch}>
            <Benchmark current={selectedId} core={health?.core ?? []} />
          </div>
          <div className="query-view" hidden={batch}>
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
                    {health ? `${connectedCount}/3 引擎已配置或可达` : '桥接服务未启动'}
                  </span>
                  <span>
                    {running
                      ? `查询中… ${progress?.round ?? 0}/${progress?.total ?? RUNS}`
                      : `结果 ${displayRows.length} 行`}
                  </span>
                  <span>
                    {running
                      ? `完成 ${progress?.round ?? 0} 轮`
                      : result.ranAt
                        ? `运行于 ${result.ranAt}`
                        : '尚未运行'}
                  </span>
                </div>

              </div>

              <div className="query-hero-side">
                <div className="hero-stat">
                  <span>查询类别</span>
                  <strong>{batch ? '批量性能测试' : query.category}</strong>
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
                  <strong>{displayRows.length.toLocaleString('zh-CN')}</strong>
                </div>
              </div>
            </section>

            {error ? (
              <div className="panel error-banner">
                <strong>运行提示</strong> {error}
              </div>
            ) : null}

            <ParamForm
              query={{
                ...query,
                params: query.params.map((p) => {
                  if (p.key !== 'genre_id') return p
                  const options = health?.source?.genres ?? []
                  if (!options.length)
                    return { ...p, type: 'text' as const, hint: '字典未加载，请输入类型 ID' }
                  return {
                    ...p,
                    options:
                      p.defaultValue === ''
                        ? [{ value: '', label: '全部类型' }, ...options]
                        : options,
                  }
                }),
              }}
              values={values}
              running={running}
              progress={progress}
              onChange={handleParamChange}
              onRun={handleRun}
              onReset={handleReset}
              onBenchmark={() => void runQuery(query, values, 5)}
              onCancel={() => {
                abortRef.current?.abort()
                requestRef.current++
                setProgress(null)
                setRunning(false)
                setError('已停止等待，已提交的引擎请求可能仍在执行。')
              }}
            />

            <div className="workspace-stack">
              <TimingPanel
                timings={result.timings}
                engines={result.engines}
                active={activeEngine}
                samples={result.samples}
                running={running}
                progress={progress}
                onSelect={(e) => {
                  setActiveEngine(e)
                  setVariant('')
                }}
              />
              {result.ranAt && !running && (
                <div className={'check ' + (check.startsWith('三库一致') ? 'pass' : '')}>
                  {check} · 按行序、字段及嵌套内容校验，数值容差 0.000001
                  {result.params && JSON.stringify(result.params) !== JSON.stringify(values) && (
                    <strong> · 参数已变更，请重新查询</strong>
                  )}
                </div>
              )}
              {!running && (
                <Insights
                  metadata={health?.source?.metadata}
                  key={query.id + activeEngine}
                  id={query.id}
                  rows={displayRows}
                  jump={jump}
                  filter={filter}
                  setFilter={setFilter}
                />
              )}
              <ResultTable
                key={query.id + activeEngine + filter + result.ranAt}
                onJump={jump}
                queryId={query.id}
                columns={query.columns}
                rows={rows}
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
                    {templates[selectedTemplate]
                      ? '引擎查询模板 · 适配器按环境选择优化版本'
                      : '查询模板不可用'}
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
                  <button type="button" className="btn btn-ghost btn-sm" onClick={handleCopy}>
                    {copied ? '已复制' : '复制'}
                  </button>
                </div>
              </div>
              {sqlOpen && (
                <div className="tools">
                  {Object.keys(templates).map((k) => (
                    <button
                      key={k}
                      aria-pressed={selectedTemplate === k}
                      onClick={() => setVariant(k)}
                    >
                      {k}
                    </button>
                  ))}
                </div>
              )}
              {sqlOpen ? (
                <pre className="code-block">
                  <code>{sqlText}</code>
                </pre>
              ) : null}
            </section>

            <section className="panel history-panel">
              <div className="panel-head">
                <div>
                  <h2 className="panel-title">最近运行</h2>
                  <p className="panel-sub">当前会话 · 实时记录</p>
                </div>
                {history.length > 0 && (
                  <button
                    className="btn btn-ghost"
                    onClick={() =>
                      download(
                        history.map((h) => ({ ...h })),
                        '运行记录',
                      )
                    }
                  >
                    导出记录
                  </button>
                )}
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
                          ENGINES.find((item) => item.key === entry.engine) ?? ENGINES[0]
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
                            <td>
                              <details>
                                <summary>{entry.title}</summary>
                                <p className="review-text">{entry.detail}</p>
                              </details>
                            </td>
                            <td>
                              <span className="history-engine">
                                <i className="history-dot" style={{ background: engine.color }} />
                                {engine.label}
                              </span>
                            </td>
                            <td className="num">{entry.ms} ms</td>
                            <td className="num">{entry.rows.toLocaleString('zh-CN')}</td>
                          </tr>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </div>
      </main>
    </div>
  )
}

export default App
