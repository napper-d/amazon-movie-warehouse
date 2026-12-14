import { useMemo, useState } from 'react'
import type { QueryDef } from '../types'

interface SidebarProps {
  queries: QueryDef[]
  selectedId: string
  onSelect: (id: string) => void
  online: boolean
  datasetVersion?: string
}

export function Sidebar({
  queries,
  selectedId,
  onSelect,
  online,
  datasetVersion,
}: SidebarProps) {
  const [keyword, setKeyword] = useState('')

  const groups = useMemo(() => {
    const text = keyword.trim().toLowerCase()
    const filtered = queries.filter((query) =>
      `${query.id} ${query.title} ${query.category}`.toLowerCase().includes(text),
    )
    const map = new Map<string, QueryDef[]>()
    for (const query of filtered) {
      const list = map.get(query.category) ?? []
      list.push(query)
      map.set(query.category, list)
    }
    return Array.from(map.entries())
  }, [queries, keyword])

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">DW</div>
        <div>
          <div className="brand-title">电影数据仓库</div>
          <div className="brand-sub">三库查询对比</div>
        </div>
      </div>

      <div className="sidebar-search">
        <input
          className="search-input"
          type="search"
          value={keyword}
          placeholder="搜索查询 ID 或名称"
          onChange={(event) => setKeyword(event.target.value)}
          aria-label="搜索查询"
        />
      </div>

      <nav className="query-nav" aria-label="查询目录">
        {groups.length === 0 ? (
          <div className="nav-empty">没有匹配的查询</div>
        ) : (
          groups.map(([category, items]) => (
            <div className="nav-group" key={category}>
              <div className="nav-group-title">{category}</div>
              {items.map((query) => (
                <button
                  key={query.id}
                  type="button"
                  className={`nav-item ${query.id === selectedId ? 'active' : ''}`}
                  onClick={() => onSelect(query.id)}
                  aria-current={query.id === selectedId ? 'page' : undefined}
                >
                  <span className="nav-id">{query.id}</span>
                  <span className="nav-title">{query.title}</span>
                </button>
              ))}
            </div>
          ))
        )}
      </nav>

      <div className="sidebar-foot">
        <div className="foot-row">
          <span className={`foot-dot ${online ? '' : 'foot-dot-off'}`} />
          数据版本 v{datasetVersion ?? '未连接'}
        </div>
        <div className="foot-row muted">
          {online ? '实时桥接 · 本机引擎' : '桥接服务未启动'}
        </div>
      </div>
    </aside>
  )
}
