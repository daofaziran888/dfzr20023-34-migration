/** 计量迁移与对账 API：触发回填、查台账与对账单、导出对账/计量版 CSV。 */
import { request } from './client'

export type LedgerItem = {
  id: number
  module: string
  entry_id: number
  field: string
  raw_value: string | null
  unit: string | null
  kg: number | null
  source: string | null
  status: string
  reason: string | null
  run_id: string | null
  migrated_at: string | null
}

export type ReconciliationLine = {
  module: string
  entry_id: number
  field: string
  raw_value: string
  kg_value: number | null
  unit: string | null
  source: string | null
  ledger_status: string
  ledger_reason: string
  raw_lookup: string
  source_lookup: string
  consistent: boolean
}

export type BalanceLine = {
  feed_type: string
  purchased_kg: number
  fed_total_kg: number
  fed_on_switch_day_kg: number
  remaining_kg: number
}

export type HandoverItem = {
  entry_id: number
  module: string
  raw_value: string
  route: string
  reason: string
  verify_entry: string
}

export type ReconciliationStatement = {
  switch_date: string
  purchase_lines: ReconciliationLine[]
  feed_lines: ReconciliationLine[]
  dedup_findings: Array<Record<string, unknown>>
  balances: BalanceLine[]
  pending_review_count: number
  inconsistent_count: number
  handover: HandoverItem[]
  handover_note: string
}

export type MigrationSummary = {
  run_id: string
  processed: number
  migrated: number
  skipped: number
  pending_review: number
  discrepancy: number
  by_module: Record<string, Record<string, number>>
}

export async function runMigration(): Promise<MigrationSummary> {
  const response = await request('/api/measurement/migration/run', { method: 'POST' })
  if (!response.ok) throw new Error('计量回填执行失败')
  return (await response.json()).summary as MigrationSummary
}

export async function getLedger(status = ''): Promise<LedgerItem[]> {
  const query = new URLSearchParams()
  if (status) query.set('status', status)
  const response = await request(`/api/measurement/ledger?${query}`)
  if (!response.ok) throw new Error('迁移台账读取失败')
  return (await response.json()).items as LedgerItem[]
}

export async function getReconciliation(switchDate: string): Promise<ReconciliationStatement> {
  const response = await request(
    `/api/measurement/reconciliation?switch_date=${encodeURIComponent(switchDate)}`,
  )
  if (!response.ok) throw new Error('对账单读取失败')
  return (await response.json()).statement as ReconciliationStatement
}

function download(url: string, filename: string): Promise<void> {
  return request(url).then(async (response) => {
    if (!response.ok) throw new Error('导出失败')
    const objectUrl = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = filename
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
    URL.revokeObjectURL(objectUrl)
  })
}

export function downloadReconciliation(switchDate: string): Promise<void> {
  return download(
    `/api/measurement/reconciliation/export?switch_date=${encodeURIComponent(switchDate)}`,
    `measurement_reconciliation_${switchDate}.csv`,
  )
}

export function downloadMetricExport(module: string): Promise<void> {
  return download(`/api/${module}/export/metric`, `${module}_metric.csv`)
}
