import type { Engine, TimingMap } from '../types'
import { ENGINES } from '../types'

interface TimingPanelProps {
  timings: TimingMap
  active: Engine
  rowCount: number
  onSelect: (engine: Engine) => void
}

export function TimingPanel({ timings, active, rowCount, onSelect }: TimingPanelProps) {
  const max = Math.max(...Object.values(timings))

  return (
    <section className="panel timing-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">三库耗时</h2>
          <p className="panel-sub">单位毫秒 · warm cache · 演示数据</p>
        </div>
        <span className="result-badge">三库结果一致</span>
      </div>

      <div className="engine-grid">
        {ENGINES.map((engine) => (
          <button
            key={engine.key}
            type="button"
            className={`engine-card ${active === engine.key ? 'active' : ''}`}
            onClick={() => onSelect(engine.key)}
            aria-pressed={active === engine.key}
          >
            <span className="engine-name">
              <i className="engine-dot" style={{ background: engine.color }} />
              {engine.label}
            </span>
            <span className="engine-ms">
              {timings[engine.key]}
              <small>ms</small>
            </span>
            <span className="engine-meta">
              {engine.short} · {rowCount} 行
            </span>
          </button>
        ))}
      </div>

      <div className="bar-chart">
        {ENGINES.map((engine) => (
          <div className="bar-row" key={engine.key}>
            <span className="bar-label">{engine.label}</span>
            <div className="bar-track">
              <span
                className="bar-fill"
                style={{
                  width: `${Math.max(6, (timings[engine.key] / max) * 100)}%`,
                  background: engine.color,
                }}
              />
            </div>
            <span className="bar-value">{timings[engine.key]} ms</span>
          </div>
        ))}
      </div>
    </section>
  )
}
