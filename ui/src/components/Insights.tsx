import { useState } from 'react'
import type { Row } from '../types'

type Jump = (id: string, key?: string, value?: string) => void
import { group } from '../analysis'
function Stats({ data }: { data: Record<string, string | number> }) {
  return (
    <div className="stat-grid">
      {Object.entries(data).map(([key, v]) => (
        <div key={key}>
          <small>{key}</small>
          <strong>{v.toLocaleString('zh-CN')}</strong>
        </div>
      ))}
    </div>
  )
}
function counts(rows: Row[], key: string) {
  const data: Record<string, number> = {}
  for (const r of rows) {
    const k = String(r[key])
    data[k] = (data[k] ?? 0) + 1
  }
  return data
}
function Relations({ rows, jump }: { rows: Row[]; jump: Jump }) {
  const [focus, setFocus] = useState(0)
  const r = rows[focus] ?? rows[0]
  const people = ['actor', 'director', 'person1', 'person2', 'person3'].filter((k) => r[k + '_id'])
  const label = r.collaboration_count ?? r.entity_count
  const links = rows
    .slice(0, 10)
    .map((row, i) => ({ row, i, keys: people.map((k) => String(row[k + '_id'])) }))
  const nodes = new Map<string, { name: string; role: string }>()
  for (const { row } of links)
    for (const k of people)
      nodes.set(String(row[k + '_id']), {
        name: String(row[k + '_name']),
        role: k === 'director' ? '导演' : '演员',
      })
  const list = Array.from(nodes.keys())
  const point = (id: string) => {
    const i = list.indexOf(id)
    const perSide = Math.ceil(list.length / 2)
    const left = i < perSide
    const total = left ? perSide : list.length - perSide
    const y = total === 1 ? height / 2 : 40 + ((height - 80) * (i % perSide)) / (total - 1)
    return { x: left ? 192 : 568, y, left }
  }
  const height = Math.max(330, Math.ceil(list.length / 2) * 32 + 20)
  const center = (i: number) => 24 + (i * (height - 48)) / Math.max(1, links.length - 1)
  const selected = links[focus] ?? links[0]
  return (
    <>
      <h2 className="panel-title">合作关系 · 选择排名查看人物</h2>
      <div className="tools">
        {rows.slice(0, 10).map((_, i) => (
          <button aria-pressed={i === focus} key={i} onClick={() => setFocus(i)}>
            #{i + 1}
          </button>
        ))}
      </div>
      <div className="graph-wrap">
        <svg viewBox={'0 0 760 ' + height} aria-label="合作网络，中心为组合排名，左右为去重人物">
          {links.map(({ i, keys }) => (
            <g key={i}>
              {keys.map((id) => {
                const { x, y, left } = point(id)
                const bend = left ? 265 : 495
                return (
                  <path
                    key={id}
                    d={`M${x} ${y} C ${bend} ${y} ${bend} ${center(i)} 380 ${center(i)}`}
                    fill="none"
                    stroke={focus === i ? '#4f46e5' : '#cbd5e1'}
                    strokeWidth={focus === i ? 2.8 : 1.2}
                  />
                )
              })}
            </g>
          ))}
          {links.map(({ i, row }) => (
            <g
              key={i}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === 'Enter') setFocus(i)
              }}
              onClick={() => setFocus(i)}
              transform={'translate(380 ' + center(i) + ')'}
            >
              <rect
                x="-55"
                y="-12"
                width="110"
                height="24"
                rx="9"
                fill={focus === i ? '#4f46e5' : '#eef2ff'}
              />
              <text textAnchor="middle" y="4" fill={focus === i ? 'white' : '#334155'}>
                #{i + 1} · {row.collaboration_count ?? row.entity_count} 部
              </text>
            </g>
          ))}
          {list.map((id) => {
            const { x, y, left } = point(id)
            const { name, role } = nodes.get(id)!
            const active = selected.keys.includes(id)
            return (
              <g
                key={id}
                role="button"
                tabIndex={0}
                onClick={() => jump('P01', 'person_id', id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') jump('P01', 'person_id', id)
                }}
                transform={'translate(' + x + ' ' + y + ')'}
              >
                <title>
                  {name} · {role} · {id}
                </title>
                <circle
                  r={active ? 7 : 5}
                  fill={role === '导演' ? '#059669' : active ? '#4f46e5' : '#94a3b8'}
                />
                <text
                  x={left ? -13 : 13}
                  y="4"
                  textAnchor={left ? 'end' : 'start'}
                  fill={active ? '#4338ca' : '#475569'}
                  fontWeight={active ? 700 : 400}
                >
                  {name.length > 23 ? name.slice(0, 22) + '…' : name}
                </text>
              </g>
            )
          })}
        </svg>
      </div>
      <div className="network">
        {people.map((k) => (
          <button key={k} onClick={() => jump('P01', 'person_id', String(r[k + '_id']))}>
            {r[k + '_name']}
            <small>
              {k === 'director' ? '导演' : '演员'} · {r[k + '_id']}
            </small>
          </button>
        ))}
      </div>
      <p>
        共同出演或合作 {label} 部{' '}
        {r.review_count != null ? ' · 相关评论 ' + r.review_count + ' 条' : ''} · 点击人物查看作品
      </p>
    </>
  )
}
export function Insights({
  metadata,
  id,
  rows,
  jump,
  filter,
  setFilter,
}: {
  metadata?: Record<string, string>
  id: string
  rows: Row[]
  jump: Jump
  filter: string
  setFilter: (s: string) => void
}) {
  if (!rows.length) return null
  const r = rows[0]
  let content
  if (id === 'B14') {
    const films = rows.filter((x) => group(x) === 'IMDb 电影')
    const products = films.flatMap((x) =>
      Object.entries(JSON.parse(String(x.products)) as Record<string, Row>),
    )
    const first = films.find((x) => x.year != null)
    const valid = new Set(
      products.filter(([, p]) => p.page_status === 'valid_product').map(([asin]) => asin),
    )
    content = (
      <>
        <h2 className="panel-title">关键词命中与作品归类</h2>
        <Stats
          data={{
            命中实体: rows.length,
            电影作品: new Set(films.map((x) => x.tconst)).size,
            关联商品版本: products.length,
            有效商品页: valid.size,
            最早影片合并商品: first ? Number(first.product_count) : '无年份记录',
          }}
        />
        <p>
          按标题检索，限 IMDb 类型为 movie 且有作品编号的记录，按编号去重。版本按商品 ASIN
          统计，有效页只计
          valid_product。年份最早的匹配影片作为首部候选。标题命中不保证属于同一系列，缺少标识的作品单列待核验。
        </p>
        {first && (
          <p>
            最早匹配 · {first.year} · {first.display_title} · {first.tconst}
          </p>
        )}
        <div className="tools">
          {[
            '全部',
            ...Object.keys(
              counts(
                rows.map((x) => ({ group: group(x) })),
                'group',
              ),
            ),
          ].map((k) => (
            <button key={k} aria-pressed={filter === k} onClick={() => setFilter(k)}>
              {k} · {k === '全部' ? rows.length : rows.filter((x) => group(x) === k).length}
            </button>
          ))}
        </div>
        <div className="tools">
          {films.map((x) => (
            <button
              key={String(x.entity_id)}
              onClick={() => jump('S01', 'entity_id', String(x.entity_id))}
            >
              {x.year} · {x.tconst} · {x.product_count}
            </button>
          ))}
        </div>
      </>
    )
  } else if (id === 'D01') {
    const ratio = (n: number) =>
      r.entities ? (100 * (1 - n / Number(r.entities))).toFixed(2) + '%' : '—'
    content = (
      <>
        <h2 className="panel-title">治理中心 · 字段覆盖率</h2>
        {metadata?.source_rows && metadata.review_rows ? (
          <>
            <Stats
              data={{
                原始评论行: Number(metadata.source_rows),
                交付评论: Number(metadata.review_rows),
                当前仓库评论: Number(r.reviews),
              }}
            />
            <p>
              {metadata.review_identity} · {metadata.review_clean} · {metadata.generated_at}
            </p>
            {Number(metadata.review_rows) !== Number(r.reviews) && (
              <p>当前仓库与交付批次行数不一致，请检查装载范围。</p>
            )}
          </>
        ) : (
          <p>交付元数据不可用，以下仅展示当前仓库结果。</p>
        )}
        <Stats
          data={{
            作品实体: Number(r.entities),
            年份完整率: ratio(Number(r.missing_year)),
            IMDb覆盖率: ratio(Number(r.missing_id)),
            未来年份: Number(r.future),
            成员年份冲突: Number(r.conflicts),
          }}
        />
        <p>
          年份完整率以全部作品实体为分母。年份缺失保留空值，未来年份需要结合商品标题与匹配方式复核。
        </p>
        <div className="tools">
          <button onClick={() => jump('D04')}>SNAP 评论检查 · {r.reviews}</button>＋
          <button onClick={() => jump('D03')}>网页采集状态</button>→
          <button onClick={() => jump('B13')}>Amazon 商品分类 · {r.products}</button>→
          <button onClick={() => jump('D02')}>IMDb 补全与异常核查</button>→
          <button onClick={() => jump('B14')}>实体合并明细</button>→ 三库
        </div>
      </>
    )
  } else if (id === 'D03') {
    const total = rows.reduce((n, x) => n + Number(x.product_count), 0)
    const valid = rows
      .filter((x) => x.page_status === 'valid_product')
      .reduce((n, x) => n + Number(x.product_count), 0)
    content = (
      <>
        <Stats
          data={{
            商品总数: total,
            有效商品页: valid,
            其他状态: total - valid,
            有效率: ((100 * valid) / total).toFixed(2) + '%',
          }}
        />
        <p>数据批次分类规则 · {metadata?.product_classification ?? '未获取'}</p>
      </>
    )
  } else if (id === 'D04') {
    content = (
      <>
        <Stats
          data={{
            总评论: Number(r.reviews),
            评分异常: Number(r.invalid_rating),
            票数异常: Number(r.invalid_votes),
            缺少正文: r.missing_body == null ? '未检查' : Number(r.missing_body),
              缺少用户: r.missing_user == null ? '未检查' : Number(r.missing_user),
          }}
        />
        <p>评分为空或超出 1–5 计异常。负票数或有用票数超过总票数单独标记，不自动删除。</p>
      </>
    )
  } else if (id === 'S01') {
    content = (
      <>
        <h2 className="panel-title">{r.display_title}</h2>
        <p>
          {r.year ?? '年份缺失'} · {r.review_count} 条评论 · 均分 {r.avg_rating ?? '—'}
        </p>
        {['genres', 'directors', 'cast'].map((k, i) => (
          <div className="tools" key={k}>
            <strong>{['题材', '导演', '演员'][i]}</strong>
            {(JSON.parse(String(r[k])) as string[]).slice(0, 16).map((v, j) =>
              i ? (
                <button key={j} onClick={() => jump(i === 1 ? 'B06' : 'B07', 'person_name', v)}>
                  {v}
                </button>
              ) : (
                <span key={j}>{v}</span>
              ),
            )}
          </div>
        ))}
      </>
    )
  } else if (['B09', 'B10', 'S02', 'G03'].includes(id))
    content = <Relations rows={rows} jump={jump} />
  else if (id === 'P01')
    content = (
      <Stats
        data={{
          参演: rows.filter((x) => x.role === 'actor').length,
          执导: rows.filter((x) => x.role === 'director').length,
          署名前五的参演: rows.filter(
            (x) =>
              x.role === 'actor' && /^\d+$/.test(String(x.ordering)) && Number(x.ordering) <= 5,
          ).length,
        }}
      />
    )
  else {
    const metric = [
      'entity_count',
      'review_count',
      'product_count',
      'positive_ratio',
      'avg_rating',
      'acted_count',
      'directed_count',
    ].find((k) => typeof r[k] === 'number')
    if (!metric) return null
    const key =
      id === 'B05'
        ? 'version_count'
        : id === 'B11'
          ? 'avg_rating'
          : id === 'S03'
            ? 'positive_ratio'
            : metric
    const name = ['display_title', 'v8_class', 'name', 'name_zh', 'period', 'weekday', 'year'].find(
      (k) => k in r,
    )
    if (!name) return null
    const max = Math.max(1, ...rows.map((x) => Number(x[key])))
    const trend = ['year', 'period', 'weekday'].includes(name)
    const labels: Record<string, string> = {
      version_count: '版本数',
      entity_count: '作品数',
      review_count: '评论量',
      product_count: '商品数',
      positive_ratio: '好评率',
      avg_rating: '平均评分',
      acted_count: '参演数',
      directed_count: '导演作品数',
    }
    const non = rows.find((x) => x.v8_class === 'non_movie')
    content = (
      <>
        {non && (
          <>
            <Stats
              data={{
                明确非电影: Number(non.product_count),
                占比: (100 * Number(non.share)).toFixed(2) + '%',
                交付商品: rows.reduce((n, x) => n + Number(x.product_count), 0),
              }}
            />
            <p>
              按交付商品分类统计，未判定、剧集、合集等类别单列。此处无法推算交付前已删除的记录。
            </p>
          </>
        )}
        <h2 className="panel-title">
          {labels[key]} · {trend ? '按时段分布' : '前 ' + Math.min(8, rows.length) + ' 条'}
        </h2>
        {trend ? (
          <>
            <div className="trend">
              {rows.map((x, i) => (
                <span
                  key={i}
                  title={x[name] + ' · ' + x[key]}
                  style={{ height: (100 * Number(x[key])) / max + '%' }}
                />
              ))}
            </div>
            <div className="ticks">
              <span>{r[name]}</span>峰值 {max.toLocaleString()}
              <span>{rows.at(-1)?.[name]}</span>
            </div>
          </>
        ) : (
          rows.slice(0, 8).map((x, i) => (
            <div className="rankline" key={i}>
              <span title={String(x[name])}>{x[name]}</span>
              <i style={{ width: (100 * Number(x[key])) / max + '%' }} />
              <b>{key === 'positive_ratio' ? (Number(x[key]) * 100).toFixed(2) + '%' : x[key]}</b>
            </div>
          ))
        )}
      </>
    )
  }
  return <section className="panel insight">{content}</section>
}
