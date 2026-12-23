import { useState } from 'react'
import type { Engine, TimingMap } from '../types'
import { ENGINES } from '../types'

interface EngineRun {
  status: 'ok' | 'error' | 'unsupported' | 'not_connected'
  engine_ms?: number
  row_count?: number
  reason?: string
}

interface TimingPanelProps {
  timings: TimingMap
  engines: Partial<Record<Engine, EngineRun>>
  active: Engine
  samples?: Record<Engine, number[]>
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
  samples,
  running,
  progress,
  onSelect,
}: TimingPanelProps) {
  const values = ENGINES.map((engine) => timings[engine.key]).filter(
    (value): value is number => typeof value === 'number',
  )
  const [log, setLog] = useState(false)
  const scale = (n: number) => (log ? Math.log1p(n) : n)
  const max = values.length > 0 ? Math.max(0.001, ...values) : 1
  const okCount = values.length

  return (
    <section className={`panel timing-panel ${running ? 'timing-panel-running' : ''}`}>
      <div className="panel-head">
        <div>
          <h2 className="panel-title">三库耗时</h2>
          <p className="panel-sub">
            {running
              ? progress?.warmup
                ? '预热中，本轮不参与计时'
                : `已完成 ${progress?.round ?? 0}/${progress?.total ?? 5} 次查询`
              : '引擎耗时（毫秒） · 点击卡片切换结果'}
          </p>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => setLog(!log)}>
          {log ? '对数刻度' : '线性刻度'} ⇄
        </button>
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
              disabled={running || timing === null}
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
                  <span className="engine-status">{status ? STATUS_LABEL[status] : '—'}</span>
                )}
              </span>
              <span className="engine-meta">
                {engine.short} · {timing !== null ? `${run?.row_count ?? 0} 行` : '无数据'}
              </span>
              {timing === null && run?.reason ? (
                <span className="engine-note">{run.reason}</span>
              ) : null}
            </button>
          )
        })}
      </div>

      {samples && (
        <details className="measure">
          <summary>
            原始样本与统计 · {Math.max(...Object.values(samples).map((a) => a.length))} 次运行
          </summary>
          {ENGINES.map(({ key, label }) => {
            const a = samples[key]
            if (!a.length) return null
            const fastest = Math.min(...values)
            return (
              <p key={key}>
                {label} · {a.join(' / ')} ms · 均值{' '}
                {(a.reduce((n, x) => n + x, 0) / a.length).toFixed(2)} · 范围 {Math.min(...a)} –{' '}
                {Math.max(...a)}{' '}
                {fastest > 0 && timings[key] != null
                  ? ' · 最快耗时的 ' + (timings[key] / fastest).toFixed(2) + ' 倍'
                  : ''}
              </p>
            )
          })}
        </details>
      )}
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
                      width: `${(scale(timing) / scale(max)) * 100}%`,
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
