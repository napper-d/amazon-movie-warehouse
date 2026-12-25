import type { ParamValues, QueryDef } from '../types'

interface ParamFormProps {
  query: QueryDef
  values: ParamValues
  running: boolean
  progress?: { round: number; total: number } | null
  onChange: (key: string, value: string | number | boolean) => void
  onRun: () => void
  onBenchmark: () => void
  onCancel: () => void
  onReset: () => void
}

export function ParamForm({
  query,
  values,
  running,
  progress,
  onChange,
  onRun,
  onBenchmark,
  onCancel,
  onReset,
}: ParamFormProps) {
  return (
    <section className="panel params-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">查询参数</h2>
          <p className="panel-sub">快速查询运行一次，重复测试取中位数。</p>
        </div>
        <div className="form-actions">
          {running ? (
            <button className="btn btn-ghost" onClick={onCancel}>
              停止等待
            </button>
          ) : (
            <button className="btn btn-ghost" onClick={onBenchmark}>
              测 5 次
            </button>
          )}
          <button type="button" className="btn btn-ghost" onClick={onReset} disabled={running}>
            重置
          </button>
          <button type="button" className="btn btn-primary" onClick={onRun} disabled={running}>
            {running ? (
              <>
                <span className="spinner" />
                运行中 {progress ? `${progress.round}/${progress.total}` : ''}…
              </>
            ) : (
              '快速查询'
            )}
          </button>
        </div>
      </div>

      {query.params.length === 0 ? (
        <div className="no-params">该查询不需要参数，直接运行即可。</div>
      ) : (
        <div className="param-grid">
          {query.params.map((param) => {
            const inputId = `param-${query.id}-${param.key}`
            const checked = values[param.key] === true
            return (
              <div className="field" key={param.key}>
                <label className="field-label" htmlFor={inputId}>
                  {param.label}
                </label>

                {param.type === 'select' ? (
                  <select
                    id={inputId}
                    className="input"
                    value={String(values[param.key] ?? '')}
                    onChange={(event) => onChange(param.key, event.target.value)}
                  >
                    {param.options?.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                ) : param.type === 'boolean' ? (
                  <span className="switch">
                    <input
                      id={inputId}
                      type="checkbox"
                      checked={checked}
                      onChange={(event) => onChange(param.key, event.target.checked)}
                    />
                    <span className="switch-track" aria-hidden="true" />
                    <span className="switch-text">{checked ? '开启' : '关闭'}</span>
                  </span>
                ) : (
                  <input
                    id={inputId}
                    className="input"
                    type={param.type}
                    value={String(values[param.key] ?? '')}
                    onChange={(event) =>
                      onChange(
                        param.key,
                        param.type === 'number'
                          ? event.target.value === ''
                            ? ''
                            : Number(event.target.value)
                          : event.target.value,
                      )
                    }
                  />
                )}

                {param.hint ? <span className="field-hint">{param.hint}</span> : null}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
