<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  fetchSpanPayload,
  fetchTraceDetail,
  submitHumanReview,
  type SpanPayload,
  type TraceDetail,
} from '@/api/client'

const props = defineProps<{
  modelValue: boolean
  traceId: string | null
}>()

const emit = defineEmits<{
  'update:modelValue': [val: boolean]
}>()

const loading = ref(false)
const trace = ref<TraceDetail | null>(null)
const selectedSpanId = ref<string | null>(null)
const highlightedSpanIds = ref<string[]>([])
const spanPayload = ref<SpanPayload | null>(null)
const payloadLoading = ref(false)

const minStartMs = computed(() => {
  if (!trace.value || trace.value.spans.length === 0) return 0
  return Math.min(...trace.value.spans.map((s) => s.start_time_ms))
})

const totalDurationMs = computed(() => {
  if (!trace.value || trace.value.spans.length === 0) return 1
  const maxEnd = Math.max(...trace.value.spans.map((s) => s.start_time_ms + s.duration_ms))
  return Math.max(1, maxEnd - minStartMs.value)
})

const indentedSpans = computed(() => {
  if (!trace.value) return []
  const byParent = new Map<string | null, typeof trace.value.spans>()
  const knownIds = new Set(trace.value.spans.map((s) => s.span_id))
  for (const sp of trace.value.spans) {
    const parentKey = sp.parent_span_id && knownIds.has(sp.parent_span_id) ? sp.parent_span_id : null
    const list = byParent.get(parentKey) ?? []
    list.push(sp)
    byParent.set(parentKey, list)
  }

  const ordered: { span: (typeof trace.value.spans)[number]; depth: number }[] = []
  const walk = (parentId: string | null, depth: number) => {
    const children = byParent.get(parentId) ?? []
    for (const child of children) {
      ordered.push({ span: child, depth })
      walk(child.span_id, Math.min(depth + 1, 4))
    }
  }
  walk(null, 0)
  return ordered
})

async function loadTrace() {
  if (!props.traceId) return
  loading.value = true
  spanPayload.value = null
  highlightedSpanIds.value = []
  try {
    trace.value = await fetchTraceDetail(props.traceId)
    if (trace.value.spans.length > 0) {
      await selectSpan(trace.value.spans[0].span_id)
    }
  } finally {
    loading.value = false
  }
}

async function selectSpan(spanId: string) {
  selectedSpanId.value = spanId
  payloadLoading.value = true
  try {
    spanPayload.value = await fetchSpanPayload(spanId)
  } finally {
    payloadLoading.value = false
  }
}

async function focusEvidenceSpan(spanId: string) {
  highlightedSpanIds.value = [spanId]
  await selectSpan(spanId)
  const el = document.getElementById(`span-row-${spanId}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function handleHumanOverride(scoreId: number, value: number) {
  await submitHumanReview(scoreId, value)
  ElMessage.success('人工复核分数已保存并计入校准统计')
  await loadTrace()
}

function spanBarStyle(startMs: number, durMs: number) {
  const left = ((startMs - minStartMs.value) / totalDurationMs.value) * 100
  const width = Math.max(3, (durMs / totalDurationMs.value) * 100)
  return { left: `${Math.min(97, left)}%`, width: `${Math.min(100 - left, width)}%` }
}

function tierTagType(tier: string): 'success' | 'warning' | 'danger' | 'info' {
  if (tier === 'L0') return 'info'
  if (tier === 'L1') return 'success'
  if (tier === 'L2') return 'warning'
  return 'danger'
}

watch(
  () => [props.modelValue, props.traceId],
  ([visible]) => {
    if (visible && props.traceId) loadTrace()
  },
)
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    title="微观 Trace 瀑布流与 7 维证据溯源"
    size="88%"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-loading="loading" class="trace-container">
      <div v-if="trace" class="trace-header">
        <el-descriptions :column="4" border size="small">
          <el-descriptions-item label="Trace ID">{{ trace.trace_id }}</el-descriptions-item>
          <el-descriptions-item label="版本">{{ trace.agent_version }}</el-descriptions-item>
          <el-descriptions-item label="耗时 / Token">
            {{ trace.total_latency_ms }}ms · {{ trace.total_tokens }} tok
          </el-descriptions-item>
          <el-descriptions-item label="来源 / 状态">
            <el-tag size="small">{{ trace.source }}</el-tag>
            <el-tag
              size="small"
              :type="trace.status === 'OK' ? 'success' : 'danger'"
              style="margin-left: 6px"
            >
              {{ trace.status }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="用户输入" :span="2">{{ trace.user_input }}</el-descriptions-item>
          <el-descriptions-item label="最终回复" :span="2">{{ trace.final_output }}</el-descriptions-item>
        </el-descriptions>
      </div>

      <div v-if="trace" class="trace-columns">
        <!-- Left: Span Waterfall -->
        <div class="col-waterfall">
          <h4>全链路 Span 瀑布流 ({{ trace.spans.length }})</h4>
          <div
            v-for="item in indentedSpans"
            :id="`span-row-${item.span.span_id}`"
            :key="item.span.span_id"
            class="span-row"
            :class="{
              active: selectedSpanId === item.span.span_id,
              highlighted: highlightedSpanIds.includes(item.span.span_id),
            }"
            :style="{ marginLeft: `${item.depth * 14}px` }"
            @click="selectSpan(item.span.span_id)"
          >
            <div class="span-meta">
              <span v-if="item.depth > 0" class="tree-branch">└</span>
              <el-tag size="small" effect="plain">{{ item.span.span_type }}</el-tag>
              <span class="span-name">{{ item.span.name }}</span>
              <span class="span-dur">{{ item.span.duration_ms }}ms</span>
            </div>
            <div class="span-track">
              <div
                class="span-bar"
                :class="item.span.status.toLowerCase()"
                :style="spanBarStyle(item.span.start_time_ms, item.span.duration_ms)"
              />
            </div>
          </div>
        </div>

        <!-- Middle: Span Payload Inspector -->
        <div v-loading="payloadLoading" class="col-payload">
          <h4>Span 载荷详情 ({{ selectedSpanId || '-' }})</h4>
          <div v-if="spanPayload">
            <div class="payload-label">Input Payload</div>
            <pre class="json-box">{{ JSON.stringify(spanPayload.input_payload, null, 2) }}</pre>
            <div class="payload-label">Output Payload</div>
            <pre class="json-box">{{ JSON.stringify(spanPayload.output_payload, null, 2) }}</pre>
          </div>
          <el-empty v-else description="点击左侧任意 Span 加载载荷" />
        </div>

        <!-- Right: 7D Evidence Cards & Human Review -->
        <div class="col-evidence">
          <h4>7 维评估证据与人工校准</h4>
          <el-empty v-if="trace.dimension_scores.length === 0" description="暂无离线 7 维评分记录" />
          <div v-for="ds in trace.dimension_scores" :key="ds.id" class="evidence-card">
            <div class="ev-head">
              <strong>{{ ds.dimension }}</strong>
              <div class="ev-tags">
                <el-tag size="small" :type="tierTagType(ds.judge_tier)">{{ ds.judge_tier }}</el-tag>
                <el-tag size="small" :type="ds.passed ? 'success' : 'danger'">
                  {{ ds.score.toFixed(2) }}
                </el-tag>
                <el-tag v-if="ds.is_redline_hit" size="small" type="danger" effect="dark">
                  红线命中
                </el-tag>
              </div>
            </div>
            <p class="ev-reason">{{ ds.reason }}</p>
            <div v-if="ds.evidence_span_ids && ds.evidence_span_ids.length" class="ev-links">
              <span>证据定位：</span>
              <el-button
                v-for="sid in ds.evidence_span_ids"
                :key="sid"
                link
                type="primary"
                size="small"
                @click="focusEvidenceSpan(sid)"
              >
                {{ sid }}
              </el-button>
            </div>
            <div class="ev-human">
              <span>人工复核：</span>
              <el-button-group size="small">
                <el-button @click="handleHumanOverride(ds.id, 1.0)">通过 (1.0)</el-button>
                <el-button @click="handleHumanOverride(ds.id, 0.5)">部分 (0.5)</el-button>
                <el-button @click="handleHumanOverride(ds.id, 0.0)">失败 (0.0)</el-button>
              </el-button-group>
              <el-tag v-if="ds.human_override_score !== null" size="small" type="info">
                人工: {{ ds.human_override_score }}
              </el-tag>
            </div>
          </div>
        </div>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.trace-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.trace-columns {
  display: grid;
  grid-template-columns: 1.1fr 1.2fr 1.1fr;
  gap: 14px;
  min-height: 520px;
}

.col-waterfall,
.col-payload,
.col-evidence {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px;
  background: #fff;
  overflow-y: auto;
  max-height: 68vh;
}

.span-row {
  padding: 8px;
  border-radius: 6px;
  cursor: pointer;
  margin-bottom: 6px;
  border: 1px solid transparent;
}

.span-row:hover {
  background: #f8fafc;
}

.span-row.active {
  background: #eff6ff;
  border-color: #38bdf8;
}

.span-row.highlighted {
  background: #fef3c7;
  border-color: #f59e0b;
}

.span-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  margin-bottom: 4px;
}

.tree-branch {
  color: #94a3b8;
  font-family: monospace;
}

.span-name {
  font-weight: 500;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
}

.span-dur {
  color: #64748b;
  font-size: 12px;
}

.span-track {
  position: relative;
  height: 8px;
  background: #f1f5f9;
  border-radius: 4px;
}

.span-bar {
  position: absolute;
  top: 0;
  height: 8px;
  border-radius: 4px;
  background: #0284c7;
}

.span-bar.warn {
  background: #f59e0b;
}

.span-bar.error {
  background: #ef4444;
}

.payload-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  margin: 8px 0 4px;
}

.json-box {
  background: #0f172a;
  color: #e2e8f0;
  padding: 10px;
  border-radius: 6px;
  font-size: 12px;
  overflow-x: auto;
  max-height: 240px;
  white-space: pre-wrap;
  word-break: break-all;
}

.evidence-card {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 10px;
  margin-bottom: 10px;
}

.ev-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.ev-tags {
  display: flex;
  gap: 4px;
}

.ev-reason {
  font-size: 12px;
  color: #334155;
  margin: 6px 0;
  line-height: 1.5;
}

.ev-links,
.ev-human {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  margin-top: 6px;
}
</style>
