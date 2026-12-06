<template>
  <section class="page" data-module="measurement">
    <header class="page-head">
      <div>
        <h2>计量迁移对账</h2>
        <p class="page-desc">
          旧文本计量（如 0.8t、120kg）回填为带原值的公斤计量，原值与迁移来源同时可查，供两班交接核对。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="run-migration" type="button" :disabled="running" @click="triggerMigration">
          {{ running ? '回填中…' : '执行/重跑回填' }}
        </button>
        <button class="btn" type="button" @click="exportStatement">导出对账单</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">本次已回填(条)</span>
        <strong class="stat-value">{{ summary?.migrated ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">重跑跳过(条)</span>
        <strong class="stat-value">{{ summary?.skipped ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待人工核查(条)</span>
        <strong class="stat-value">{{ statement?.pending_review_count ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">口径不一致(条)</span>
        <strong class="stat-value">{{ statement?.inconsistent_count ?? '—' }}</strong>
      </article>
    </div>

    <p v-if="message" class="page-foot">{{ message }}</p>
    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>

    <form class="filter-bar" @submit.prevent="reload">
      <label class="filter-item">
        <span>切换当日</span>
        <input v-model="switchDate" data-testid="switch-date" type="date" />
      </label>
      <button class="btn" data-testid="query" type="submit">核对</button>
    </form>

    <h3>切换当日余量（公斤口径）</h3>
    <div class="table-scroll">
      <table class="data-table" data-testid="balance-table">
        <thead>
          <tr>
            <th>饲料类型</th>
            <th>累计采购(kg)</th>
            <th>累计投喂(kg)</th>
            <th>切换当日投喂(kg)</th>
            <th>余量(kg)</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in statement?.balances ?? []" :key="row.feed_type">
            <td>{{ row.feed_type }}</td>
            <td>{{ formatNum(row.purchased_kg) }}</td>
            <td>{{ formatNum(row.fed_total_kg) }}</td>
            <td>{{ formatNum(row.fed_on_switch_day_kg) }}</td>
            <td>{{ formatNum(row.remaining_kg) }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <h3>采购与投喂计量核对（原值与公斤值并列）</h3>
    <div class="table-scroll">
      <table class="data-table" data-testid="reconcile-table">
        <thead>
          <tr>
            <th>模块</th>
            <th>记录ID</th>
            <th>原输入(旧口径)</th>
            <th>公斤值(kg)</th>
            <th>单位</th>
            <th>计量来源</th>
            <th>台账状态</th>
            <th>来源追溯/核对说明</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="line in reconcileLines" :key="`${line.module}-${line.entry_id}-${line.field}`">
            <td>{{ moduleLabel(line.module) }}</td>
            <td>{{ line.entry_id }}</td>
            <td>{{ line.raw_value }}</td>
            <td>{{ line.kg_value ?? '—' }}</td>
            <td>{{ line.unit ?? '—' }}</td>
            <td>{{ sourceLabel(line.source) }}</td>
            <td>{{ ledgerStatusLabel(line.ledger_status) }}</td>
            <td>{{ line.source_lookup }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <h3>交班差额路由</h3>
    <p class="page-desc">{{ statement?.handover_note }}</p>
    <div class="table-scroll">
      <table class="data-table" data-testid="handover-table">
        <thead>
          <tr>
            <th>记录ID</th>
            <th>模块</th>
            <th>原值</th>
            <th>差额去向</th>
            <th>原因</th>
            <th>再核实入口</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in statement?.handover ?? []" :key="`${item.entry_id}-${index}`">
            <td>{{ item.entry_id }}</td>
            <td>{{ moduleLabel(item.module) }}</td>
            <td>{{ item.raw_value }}</td>
            <td>{{ item.route }}</td>
            <td>{{ item.reason }}</td>
            <td>{{ item.verify_entry }}</td>
          </tr>
          <tr v-if="!(statement?.handover ?? []).length">
            <td colspan="6" class="empty-state">无待办差额，两班账目一致</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  downloadReconciliation,
  getReconciliation,
  runMigration,
  type MigrationSummary,
  type ReconciliationLine,
  type ReconciliationStatement,
} from '@/api/measurement-service'

const switchDate = ref('2026-12-06')
const statement = ref<ReconciliationStatement | null>(null)
const summary = ref<MigrationSummary | null>(null)
const running = ref(false)
const message = ref('')
const errorMessage = ref('')

const reconcileLines = computed<ReconciliationLine[]>(() => {
  if (!statement.value) return []
  return [...statement.value.purchase_lines, ...statement.value.feed_lines]
})

function formatNum(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3)
}

function moduleLabel(module: string): string {
  return module === 'feed_purchase' ? '饲料采购' : module === 'feed_log' ? '投喂记录' : module
}

function sourceLabel(source: string | null): string {
  if (source === 'legacy_text') return '旧文本解析'
  if (source === 'kg_entry') return '新计量页录入'
  return '—'
}

function ledgerStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    migrated: '已回填',
    pending_review: '待核查',
    discrepancy: '有差异',
    not_migrated: '未回填',
  }
  return labels[status] ?? status
}

async function reload() {
  errorMessage.value = ''
  try {
    statement.value = await getReconciliation(switchDate.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '对账单读取失败'
  }
}

async function triggerMigration() {
  running.value = true
  errorMessage.value = ''
  message.value = ''
  try {
    summary.value = await runMigration()
    message.value = `回填完成：新回填 ${summary.value.migrated} 条，跳过 ${summary.value.skipped} 条，待核查 ${summary.value.pending_review} 条`
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回填失败'
  } finally {
    running.value = false
  }
}

async function exportStatement() {
  try {
    await downloadReconciliation(switchDate.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

onMounted(reload)
</script>
