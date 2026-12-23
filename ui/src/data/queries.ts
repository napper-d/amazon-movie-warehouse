import type { QueryDef } from '../types'

export const QUERIES: QueryDef[] = [
  {
    id: 'B01',
    category: '时间',
    title: '年度电影数',
    description:
      '按上映年份统计有年份的作品实体。默认截至今年，缺失年份和异常值可在治理查询中查看。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: new Date().getFullYear() },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    profile: 'scan',
  },
  {
    id: 'B02',
    category: '时间',
    title: '年度评论量与均分',
    description: '按评论时间聚合电影评论量与平均评分。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: new Date().getFullYear() },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    profile: 'scan',
  },
  {
    id: 'B03',
    category: '时间',
    title: '月度 / 季度评论量',
    description: '固定某一年，按月或按季度拆分电影评论量。',
    params: [
      { key: 'year', label: '年份', type: 'number', defaultValue: 2010 },
      {
        key: 'granularity',
        label: '粒度',
        type: 'select',
        defaultValue: 'month',
        options: [
          { value: 'month', label: '按月' },
          { value: 'quarter', label: '按季度' },
        ],
      },
    ],
    columns: [
      { key: 'period', label: '期间' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    profile: 'scan',
  },
  {
    id: 'B04',
    category: '时间',
    title: '周几评论量',
    description: '按星期几统计电影评论量，观察观影讨论的周期性。',
    params: [
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: new Date().getFullYear() },
    ],
    columns: [
      { key: 'weekday', label: '星期', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
    ],
    profile: 'scan',
  },
  {
    id: 'B05',
    category: '片名',
    title: '片名检索与版本数',
    description: '按关键词检索作品，返回版本数与评论量。',
    params: [
      { key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry' },
      { key: 'limit', label: '返回条数', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID', width: 112 },
      { key: 'display_title', label: '片名', clip: true, lines: 2 },
      { key: 'year', label: '年份', align: 'right', format: 'year', width: 52 },
      { key: 'version_count', label: '版本数', align: 'right', format: 'integer', width: 56 },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer', width: 56 },
    ],
    profile: 'point',
  },
  {
    id: 'B06',
    category: '人物',
    title: '导演作品数',
    description: '按人物查询导演作品数量，可切换严格 IMDb 口径。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Alfred Hitchcock' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'directed_count', label: '导演作品数', align: 'right', format: 'integer' },
    ],
    profile: 'point',
  },
  {
    id: 'B07',
    category: '人物',
    title: '演员参演 / 主演作品数',
    description: '分别统计全部参演与主演作品数，主演用 billing order 前 5 作为代理。',
    params: [
      { key: 'person_name', label: '人物姓名', type: 'text', defaultValue: 'Charles King' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'person_id', label: '人物 ID' },
      { key: 'name', label: '姓名' },
      { key: 'acted_count', label: '参演作品数', align: 'right', format: 'integer' },
      { key: 'lead_count', label: '主演作品数', align: 'right', format: 'integer' },
    ],
    profile: 'point',
  },
  {
    id: 'B08',
    category: '类型',
    title: '类型电影数',
    description: '按类型统计作品数量，严格口径只使用 IMDb 来源。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '' },
      { key: 'strict', label: '严格口径', type: 'boolean', defaultValue: true },
    ],
    columns: [
      { key: 'genre_id', label: '类型 ID' },
      { key: 'name_zh', label: '类型' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
    ],
    profile: 'scan',
  },
  {
    id: 'B09',
    category: '关系',
    title: '演员—演员合作 TopN',
    description: '统计共同出演同一作品的演员对，按合作次数排序。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 2 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
      { key: 'genre_id', label: '限定类型', type: 'select', defaultValue: '' },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    profile: 'relation',
  },
  {
    id: 'B10',
    category: '关系',
    title: '导演—演员合作 TopN',
    description: '统计导演与演员在同一作品中的合作次数。',
    params: [
      { key: 'min_collaborations', label: '最少合作次数', type: 'number', defaultValue: 2 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'director_id', label: '导演 ID' },
      { key: 'director_name', label: '导演' },
      { key: 'actor_id', label: '演员 ID' },
      { key: 'actor_name', label: '演员' },
      { key: 'collaboration_count', label: '合作次数', align: 'right', format: 'integer' },
    ],
    profile: 'relation',
  },
  {
    id: 'B11',
    category: '评价',
    title: '高分电影 TopN',
    description: '在评论数达到阈值的前提下，按平均评分返回高分作品。',
    params: [
      { key: 'min_reviews', label: '最少评论数', type: 'number', defaultValue: 5 },
      { key: 'min_rating', label: '最低均分', type: 'number', defaultValue: 4.0 },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    profile: 'point',
  },
  {
    id: 'B12',
    category: '类型',
    title: '类型 + 年代统计',
    description: '限定类型与年份范围，按年统计作品数、评论量与均分。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'G_DRAMA' },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: new Date().getFullYear() },
    ],
    columns: [
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'entity_count', label: '实体数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '平均评分', align: 'right', format: 'decimal' },
    ],
    profile: 'scan',
  },
  {
    id: 'B13',
    category: '溯源',
    title: '非电影数据量',
    description: '按 v8 分类统计商品构成，说明交付包中非电影数据的规模。',
    params: [],
    columns: [
      { key: 'v8_class', label: 'v8 类别' },
      { key: 'product_count', label: '商品数', align: 'right', format: 'integer' },
      { key: 'share', label: '占比', align: 'right', format: 'percent' },
    ],
    profile: 'scan',
  },
  {
    id: 'B14',
    category: '溯源',
    title: '哈利波特系列溯源',
    description: '从关键词回到命中实体与商品版本，回答“这个数字怎么来的”。',
    params: [{ key: 'keyword', label: '关键词', type: 'text', defaultValue: 'Harry Potter' }],
    columns: [
      { key: 'entity_id', label: '实体 ID', width: 112 },
      { key: 'display_title', label: '片名', clip: true, lines: 2 },
      { key: 'year', label: '年份', align: 'right', format: 'year', width: 52 },
      { key: 'tconst', label: 'IMDb', width: 92 },
      { key: 'imdb_title_type', label: '作品类型', width: 78 },
      { key: 'method', label: '合并依据', width: 80 },
      { key: 'product_count', label: '版本数', align: 'right', format: 'integer', width: 52 },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer', width: 56 },
    ],
    profile: 'relation',
  },
  {
    id: 'S01',
    category: '展示',
    title: '实体全景',
    description: '单个作品的全景视图：属性、类型、主创与评论统计。',
    params: [
      { key: 'entity_id', label: '实体 ID / tconst', type: 'text', defaultValue: 'EB000L212HC' },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'year', label: '年份', align: 'right', format: 'year' },
      { key: 'runtime_minutes', label: '片长', align: 'right', format: 'integer' },
      { key: 'imdb_title_type', label: '类型' },
      { key: 'genres', label: '题材' },
      { key: 'directors', label: '导演' },
      { key: 'cast', label: '演员名单' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'avg_rating', label: '均分', align: 'right', format: 'decimal' },
    ],
    profile: 'point',
  },
  {
    id: 'S02',
    category: '展示',
    title: '类型内演员组合',
    description: '按共同出演作品的评论总量排名，同分时优先展示合作次数更多的双人组合。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: 'G_DRAMA' },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'person1_id', label: '演员 1 ID' },
      { key: 'person1_name', label: '演员 1' },
      { key: 'person2_id', label: '演员 2 ID' },
      { key: 'person2_name', label: '演员 2' },
      { key: 'entity_count', label: '合作作品数', align: 'right', format: 'integer' },
      { key: 'review_count', label: '评论总量', align: 'right', format: 'integer' },
    ],
    profile: 'relation',
  },
  {
    id: 'S03',
    category: '展示',
    title: '正面评价占比',
    description:
      '以四星及以上作为好评，仅统计至少 5 条评论且有年份的作品。',
    params: [
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '' },
      { key: 'year_from', label: '起始年份', type: 'number', defaultValue: 1900 },
      { key: 'year_to', label: '结束年份', type: 'number', defaultValue: new Date().getFullYear() },
      { key: 'top_n', label: 'TopN', type: 'number', defaultValue: 20 },
    ],
    columns: [
      { key: 'entity_id', label: '实体 ID' },
      { key: 'display_title', label: '片名' },
      { key: 'review_count', label: '评论数', align: 'right', format: 'integer' },
      { key: 'positive_count', label: '正面数', align: 'right', format: 'integer' },
      { key: 'positive_ratio', label: '正面占比', align: 'right', format: 'percent' },
    ],
    profile: 'scan',
  },
]

const year = new Date().getFullYear()
const numberParam = (key: string, label: string, defaultValue: number) => ({
  key,
  label,
  defaultValue,
  type: 'number' as const,
})
const textParam = (key: string, label: string, defaultValue = '') => ({
  key,
  label,
  defaultValue,
  type: 'text' as const,
})
const cols = (labels: Record<string, string>) =>
  Object.entries(labels).map(([key, label]) => ({ key, label }))
const movie = { entity_id: '实体 ID', display_title: '片名', year: '年份' }
const extra = { profile: 'scan' as const }
const duo = QUERIES.find((q) => q.id === 'S02')!
QUERIES.push(
  {
    ...extra,
    id: 'A01',
    category: '探索',
    title: '高级组合查询',
    description:
      '在有年份及评论的作品中同时筛选片名、主创、类型、版本与口碑。人物使用完整姓名，按评论量降序。',
    params: [
      textParam('keyword', '片名包含'),
      textParam('director', '导演'),
      textParam('actor', '演员'),
      { key: 'genre_id', label: '类型', type: 'select', defaultValue: '' },
      numberParam('year_from', '起始年份', 1900),
      numberParam('year_to', '结束年份', year),
      numberParam('min_versions', '最少版本', 1),
      numberParam('min_reviews', '最少评论', 5),
      numberParam('min_rating', '最低均分', 3),
      numberParam('min_positive', '最低好评率 (%)', 0),
      numberParam('top_n', '返回条数', 30),
    ],
    columns: [
      ...cols({ ...movie, version_count: '版本数', review_count: '评论数', avg_rating: '均分' }),
      { key: 'positive_ratio', label: '四星及以上', format: 'percent' },
    ],
  },
  {
    ...duo,
    id: 'G03',
    title: '三人演员组合',
    description: '按三人共同出演作品的评论总量排名。组合数量随演员人数增长，大类型可能较慢。',
    params: [{ ...duo.params[0], defaultValue: 'G_SCI_FI' }, duo.params[1]],
    columns: [
      ...duo.columns.slice(0, 4),
      ...cols({ person3_id: '演员 3 ID', person3_name: '演员 3' }),
      ...duo.columns.slice(4),
    ],
  },
  {
    ...extra,
    id: 'T01',
    category: '时间',
    title: '首次评论时间',
    description:
      '按每部作品在数据集中最早的评论日期统计首次出现量，仅列有记录的时段。不能推断上映日或网页上线日。周一为 1。',
    params: [
      numberParam('year', '年份', 2010),
      {
        key: 'granularity',
        label: '时间粒度',
        defaultValue: 'month',
        type: 'select',
        options: [
          { value: 'month', label: '月份' },
          { value: 'quarter', label: '季度' },
          { value: 'weekday', label: '星期' },
        ],
      },
    ],
    columns: cols({ period: '时段', entity_count: '作品数' }),
  },
  {
    ...extra,
    id: 'D01',
    category: '治理',
    title: '数据质量总览',
    description: '统计仓内实体、商品、评论及缺失和冲突记录。未来年份以指定截止年为界。',
    params: [numberParam('year', '截止年份', year)],
    columns: cols({
      entities: '作品',
      missing_year: '年份缺失',
      missing_id: 'IMDb ID 缺失',
      future: '未来年份',
      conflicts: '年份冲突',
      products: '商品',
      reviews: '评论',
    }),
  },
  {
    ...extra,
    id: 'D02',
    category: '治理',
    title: '异常年份追踪',
    description: '逐商品核对未来年份、IMDb 匹配与合并规则，最多显示 200 行。未来年份仅标记待核查。',
    params: [numberParam('year', '截止年份', year)],
    columns: cols({
      ...movie,
      tconst: 'IMDb',
      method: '合并依据',
      confidence: '置信度',
      asin: 'ASIN',
      title: '商品名',
      imdb_match_status: '匹配方式',
    }),
  },
  {
    ...extra,
    id: 'P01',
    profile: 'relation',
    category: '人物',
    title: '人物作品档案',
    description: '按人物 ID 区分同名演员和导演，查看署名顺序和作品。',
    params: [textParam('person_id', '人物 ID', 'nm0454559')],
    columns: cols({ ...movie, role: '角色', ordering: '署名顺序' }),
  },
  {
    ...extra,
    id: 'D03',
    category: '治理',
    title: '网页采集与分类',
    description: '按商品采集状态、分类交叉统计。每个 ASIN 只计一次，无法推算重试请求数。',
    params: [],
    columns: cols({ page_status: '页面状态', v8_class: '商品分类', product_count: '商品数' }),
  },
  {
    ...extra,
    id: 'D04',
    category: '治理',
    title: '评论质量检查',
    description: '常规检查覆盖全部评论的评分、日期和有用票数。深度检查额外扫描正文与用户标识，可能需要数分钟。',
    params: [{ key: 'deep', label: '深度检查正文与用户', type: 'boolean', defaultValue: false }],
    columns: cols({
      reviews: '评论数',
      invalid_rating: '评分异常',
      missing_date: '日期缺失',
      invalid_votes: '票数异常',
      missing_body: '正文缺失',
      missing_user: '用户缺失',
    }),
  },
)

for (const query of QUERIES) {
  if (['B09', 'B10', 'S02', 'G03'].includes(query.id)) {
    query.params.push({
      key: 'strict',
      label: '仅 IMDb 支撑的人物关系',
      type: 'boolean',
      defaultValue: true,
    })
  }
}
