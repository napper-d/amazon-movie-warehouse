import type { Engine, TimingMap } from '../types'
import { ENGINES } from '../types'

interface EngineRun {
  status: 'ok' | 'error' | 'unsupported' | 'not_connected'
  engine_ms?: number
  reason?: string
}

interface TimingPanelProps {
  timings: TimingMap
  engines: Partial<Record<Engine, EngineRun>>
  active: Engine
  rowCount: number
  running: boolean
  progress?: { round: number; total: number; warmup?: boolean } | null
  onSelect: (engine: Engine) => void
}

const STATUS_LABEL: Record<EngineRun['status'], string> = {
  ok: '',
  error: '查询失败',
  unsupported: '不支持',
  not_connected: '未连接',
}

export function TimingPanel({
  timings,
  engines,
  active,
  rowCount,
  running,
  progress,
  onSelect,
}: TimingPanelProps) {
  const values = ENGINES.map((engine) => timings[engine.key]).filter(
    (value): value is number => typeof value === 'number',
  )
  const max = values.length > 0 ? Math.max(...values) : 1
  const okCount = values.length

  return (
    <section className={`panel timing-panel ${running ? 'timing-panel-running' : ''}`}>
      <div className="panel-head">
        <div>
          <h2 className="panel-title">三库耗时</h2>
          <p className="panel-sub">
            {running
              ? progress?.warmup
                ? '预热 1 次（不计入中位数）…'
                : `预热完成 · 正式 ${progress?.total ?? 5} 次取中位数 · 已完成 ${progress?.round ?? 0} 次`
              : '单位毫秒 · 预热 1 次后正式 5 次取中位数 · 实时数据'}
          </p>
        </div>
        <span className="result-badge">
          {running
            ? progress?.warmup
              ? '预热中'
              : `运行中 ${progress?.round ?? 0}/${progress?.total ?? 5}`
            : okCount > 0
              ? `${okCount} 个引擎返回`
              : '暂无结果'}
        </span>
      </div>

      <div className="engine-grid">
        {ENGINES.map((engine) => {
          const timing = timings[engine.key]
          const run = engines[engine.key]
          const status = run?.status
          return (
            <button
              key={engine.key}
              type="button"
              className={`engine-card ${active === engine.key ? 'active' : ''} ${timing === null ? 'engine-card-muted' : ''}`}
              onClick={() => onSelect(engine.key)}
              aria-pressed={active === engine.key}
              title={run?.reason ?? engine.short}
            >
              <span className="engine-name">
                <i className="engine-dot" style={{ background: engine.color }} />
                {engine.label}
              </span>
              <span className="engine-ms">
                {timing !== null ? (
                  <>
                    {timing}
                    <small>ms</small>
                  </>
                ) : (
                  <span className="engine-status">
                    {status ? STATUS_LABEL[status] : '—'}
                  </span>
                )}
              </span>
              <span className="engine-meta">
                {engine.short} · {timing !== null ? `${rowCount} 行` : '无数据'}
              </span>
              {timing === null && run?.reason ? (
                <span className="engine-note">{run.reason}</span>
              ) : null}
            </button>
          )
        })}
      </div>

      {okCount > 0 ? (
        <div className="bar-chart">
          {ENGINES.map((engine) => {
            const timing = timings[engine.key]
            if (timing === null) return null
            return (
              <div className="bar-row" key={engine.key}>
                <span className="bar-label">{engine.label}</span>
                <div className="bar-track">
                  <span
                    className="bar-fill"
                    style={{
                      width: `${Math.max(6, (timing / max) * 100)}%`,
                      background: engine.color,
                    }}
                  />
                </div>
                <span className="bar-value">{timing} ms</span>
              </div>
            )
          })}
        </div>
      ) : null}
    </section>
  )
}
