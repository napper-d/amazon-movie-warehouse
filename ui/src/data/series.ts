import type { CellValue, Row } from '../types'
import type { DetailItem, RowDetail } from '../components/ResultTable'

/**
 * B14 把商品版本聚合成 JSON 对象（键为 asin），展开时解析成明细卡片。
 * 对象键顺序不稳定，这里按 asin 排序后再渲染。
 */
export function seriesDetail(row: Row): RowDetail | null {
  const raw = row.products
  if (typeof raw !== 'string' || raw.length === 0) return null
  try {
    const parsed = JSON.parse(raw) as Record<string, Record<string, CellValue>>
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const items: DetailItem[] = Object.entries(parsed)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([asin, product]) => ({
        title: String(product.product_title ?? asin),
        meta: [
          asin,
          String(product.v8_class ?? ''),
          String(product.media_format ?? ''),
          String(product.page_status ?? ''),
          `${product.review_count ?? 0} 条评论`,
        ],
      }))
    return {
      items,
      emptyText: '该实体没有关联商品版本',
    }
  } catch {
    return null
  }
}
