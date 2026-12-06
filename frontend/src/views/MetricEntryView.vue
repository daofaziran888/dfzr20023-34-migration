<template>
  <section class="page" :data-module="`metric-${moduleKey}`">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }} · 新计量录入</h2>
        <p class="page-desc">
          按公斤计量，输入纯数字即按 kg 入库；系统同时保留原值，并标记来源为「新计量页录入」。
          同一班同一笔投喂在新旧页面各交一次只算一笔，重复提交不重复扣减。
        </p>
      </div>
    </header>

    <form class="filter-bar" style="flex-direction: column; align-items: stretch" @submit.prevent="submit">
      <label v-for="field in meta.fields" :key="field" class="create-field">
        <span>{{ weightField === field ? `${field}（公斤，纯数字）` : field }}</span>
        <input
          v-model="form[field]"
          :data-testid="`metric-${field}`"
          :type="weightField === field ? 'number' : 'text'"
          :step="weightField === field ? '0.001' : undefined"
          :min="weightField === field ? '0' : undefined"
        />
      </label>
      <div class="page-actions">
        <button class="btn primary" data-testid="metric-submit" type="submit" :disabled="submitting">
          {{ submitting ? '提交中…' : '按公斤登记' }}
        </button>
      </div>
    </form>

    <p v-if="errorMessage" class="error-text" data-testid="metric-error">{{ errorMessage }}</p>
    <p v-if="successMessage" class="page-foot" data-testid="metric-success">{{ successMessage }}</p>

    <h3>本模块计量记录（原值与公斤并列）</h3>
    <div class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th>
            <th v-for="field in meta.fields" :key="field">{{ field }}</th>
            <th>{{ weightField }}(kg)</th>
            <th>计量来源</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="String(row.id)">
            <td>{{ row.id }}</td>
            <td v-for="field in meta.fields" :key="field">{{ row[field] ?? '—' }}</td>
            <td>{{ row[`${weightField}_kg`] ?? '—' }}</td>
            <td>{{ sourceLabel(row[`${weightField}_source`]) }}</td>
            <td>{{ row.status }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { request } from '@/api/client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const weightField = props.moduleKey === 'feed_purchase' ? '数量' : '投喂量'

const form = ref<Record<string, string>>({})
const rows = ref<EntryRow[]>([])
const submitting = ref(false)
const errorMessage = ref('')
const successMessage = ref('')

const sourceLabel = computed(() => (source: unknown) => {
  if (source === 'legacy_text') return '旧文本解析'
  if (source === 'kg_entry') return '新计量页录入'
  return '—'
})

async function loadRows() {
  const response = await request(`/api/${props.moduleKey}?size=200`)
  if (response.ok) {
    rows.value = (await response.json()).items as EntryRow[]
  }
}

function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `metric-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

async function submit() {
  submitting.value = true
  errorMessage.value = ''
  successMessage.value = ''
  const values: Record<string, string | number> = { ...form.value }
  const kgText = form.value[weightField]
  // 新计量页明确按公斤：转成数字提交，后端标记 kg_entry；留空则交给后端必填校验。
  if (kgText !== '') {
    values[weightField] = Number(kgText)
  }
  try {
    const response = await request(`/api/${props.moduleKey}`, {
      method: 'POST',
      headers: { 'X-Idempotency-Key': newIdempotencyKey() },
      body: JSON.stringify({ values }),
    })
    const result = (await response.json()) as ActionResult
    if (!result.ok) throw new Error(result.message)
    successMessage.value = result.message
    form.value = {}
    await loadRows()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    submitting.value = false
  }
}

onMounted(loadRows)
</script>
