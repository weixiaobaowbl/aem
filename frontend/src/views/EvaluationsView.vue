<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  cancelEvalRun,
  createEvalRun,
  fetchDatasets,
  fetchEvalReport,
  fetchEvalRuns,
  fetchGates,
  fetchProjectVersions,
  rerunEvalRun,
  type AgentVersion,
  type Dataset,
  type EvalReport,
  type EvalRun,
  type GatePolicy,
} from '@/api/client'
import RadarComparisonChart from '@/components/RadarComparisonChart.vue'
import TraceWaterfallDrawer from '@/components/TraceWaterfallDrawer.vue'
import { useProjectStore } from '@/stores/project'

const projectStore = useProjectStore()
const runs = ref<EvalRun[]>([])
const selectedRunId = ref<number | null>(null)
const report = ref<EvalReport | null>(null)
const versions = ref<AgentVersion[]>([])
const datasets = ref<Dataset[]>([])
const gates = ref<GatePolicy[]>([])

const showLaunchDialog = ref(false)
const showTraceDrawer = ref(false)
const activeTraceId = ref<string | null>(null)
const failureFilter = ref<string>('')

// Live SSE progress state
const sseProgress = reactive({
  active: false,
  completed: 0,
  total: 0,
  passRate: 0,
  tierCounts: { L0: 0, L1: 0, L2: 0 } as Record<string, number>,
})
let eventSource: EventSource | null = null

const launchForm = reactive({
  agent_version_id: null as number | null,
  dataset_version_id: null as number | null,
  baseline_run_id: null as number | null,
  gate_policy_id: null as number | null,
  trials_per_case: 1,
  template_name: 'tool_agent_default',
})

const datasetVersionOptions = computed(() =>
  datasets.value.flatMap((d) =>
    d.versions.map((v) => ({
      id: v.id,
      label: `${d.name} · ${v.version_tag} (${v.case_count}条${v.is_frozen ? '·冻结' : ''})`,
    })),
  ),
)

const filteredCases = computed(() => {
  if (!report.value) return []
  if (!failureFilter.value) return report.value.cases
  return report.value.cases.filter((c) => c.failure_category === failureFilter.value)
})

function closeSse() {
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
  sseProgress.active = false
}

function subscribeRunProgress(runId: number) {
  closeSse()
  sseProgress.active = true
  eventSource = new EventSource(`/api/v1/eval-runs/${runId}/stream`)
  eventSource.onmessage = async (ev) => {
    const data = JSON.parse(ev.data)
    if (data.type === 'progress') {
      sseProgress.completed = data.completed_tasks
      sseProgress.total = data.total_tasks
      sseProgress.passRate = data.pass_rate
      if (data.tier_counts) {
        sseProgress.tierCounts = data.tier_counts
      }
    } else if (data.type === 'completed') {
      closeSse()
      ElMessage.success(`评测 Run #${runId} 已完成 · 门禁结论：${data.gate_status}`)
      await loadRunsAndReport(runId)
    }
  }
}

async function loadProjectMetadata() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  const [vList, dList, gList] = await Promise.all([
    fetchProjectVersions(pid),
    fetchDatasets(pid),
    fetchGates(pid),
  ])
  versions.value = vList
  datasets.value = dList
  gates.value = gList
  if (vList.length && !launchForm.agent_version_id) launchForm.agent_version_id = vList[0].id
  if (datasetVersionOptions.value.length && !launchForm.dataset_version_id) {
    launchForm.dataset_version_id = datasetVersionOptions.value[0].id
  }
  if (gList.length && !launchForm.gate_policy_id) launchForm.gate_policy_id = gList[0].id
}

async function loadRunsAndReport(preferRunId?: number) {
  const pid = projectStore.currentProjectId
  if (!pid) return
  runs.value = await fetchEvalRuns(pid)
  if (preferRunId) {
    selectedRunId.value = preferRunId
  } else if (!selectedRunId.value && runs.value.length > 0) {
    selectedRunId.value = runs.value[0].id
  }
  if (selectedRunId.value) {
    report.value = await fetchEvalReport(selectedRunId.value)
    if (report.value.run.status === 'PENDING' || report.value.run.status === 'RUNNING') {
      subscribeRunProgress(selectedRunId.value)
    }
  } else {
    report.value = null
  }
}

async function handleLaunchRun() {
  const pid = projectStore.currentProjectId
  if (!pid || !launchForm.agent_version_id || !launchForm.dataset_version_id) {
    ElMessage.warning('请选择被测版本与数据集快照')
    return
  }
  const run = await createEvalRun({
    project_id: pid,
    agent_version_id: launchForm.agent_version_id,
    dataset_version_id: launchForm.dataset_version_id,
    baseline_run_id: launchForm.baseline_run_id,
    gate_policy_id: launchForm.gate_policy_id,
    trials_per_case: launchForm.trials_per_case,
    template_name: launchForm.template_name,
  })
  showLaunchDialog.value = false
  ElMessage.success(`已提交评测批次 Run #${run.id}`)
  selectedRunId.value = run.id
  sseProgress.completed = 0
  sseProgress.total = run.total_tasks
  subscribeRunProgress(run.id)
  await loadRunsAndReport(run.id)
}

async function handleCancelRun() {
  if (!selectedRunId.value) return
  await cancelEvalRun(selectedRunId.value)
  closeSse()
  ElMessage.warning('已取消评测任务')
  await loadRunsAndReport(selectedRunId.value)
}

async function handleRerun(mode: 'failed_only' | 're_evaluate_only') {
  if (!selectedRunId.value) return
  const res = await rerunEvalRun(selectedRunId.value, mode)
  if (res.requeued_count === 0) {
    ElMessage.info('没有需要重跑的用例')
    return
  }
  ElMessage.success(`已重新入队 ${res.requeued_count} 条任务 (${mode})`)
  subscribeRunProgress(selectedRunId.value)
}

function openTrace(traceId: string | null) {
  if (!traceId) return
  activeTraceId.value = traceId
  showTraceDrawer.value = true
}

function exportReport(format: 'markdown' | 'json') {
  if (!selectedRunId.value) return
  window.open(`/api/v1/eval-runs/${selectedRunId.value}/report/export?format=${format}`, '_blank')
}

watch(
  () => projectStore.currentProjectId,
  async () => {
    selectedRunId.value = null
    await loadProjectMetadata()
    await loadRunsAndReport()
  },
)

watch(selectedRunId, async (val) => {
  if (val) {
    failureFilter.value = ''
    report.value = await fetchEvalReport(val)
  }
})

onMounted(async () => {
  await loadProjectMetadata()
  await loadRunsAndReport()
})

onBeforeUnmount(closeSse)
</script>

<template>
  <div class="eval-page">
    <!-- Toolbar -->
    <el-card shadow="never">
      <div class="toolbar">
        <div class="toolbar-left">
          <el-select v-model="selectedRunId" placeholder="选择评测批次" style="width: 300px">
            <el-option
              v-for="r in runs"
              :key="r.id"
              :label="`Run #${r.id} · ${r.status} · 门禁:${r.gate_status} · 通过率:${((r.pass_rate ?? 0) * 100).toFixed(1)}%`"
              :value="r.id"
            />
          </el-select>
          <el-button type="primary" @click="showLaunchDialog = true">发起新评测</el-button>
          <el-button v-if="selectedRunId" @click="handleRerun('failed_only')">重跑失败用例</el-button>
          <el-button v-if="selectedRunId" @click="handleRerun('re_evaluate_only')">
            复用 Trace 仅重评
          </el-button>
          <el-button v-if="selectedRunId" @click="exportReport('markdown')">导出 Markdown</el-button>
          <el-button v-if="selectedRunId" @click="exportReport('json')">导出 JSON</el-button>
        </div>
        <el-button v-if="sseProgress.active" type="danger" plain @click="handleCancelRun">
          取消执行
        </el-button>
      </div>

      <!-- Live SSE Progress Banner -->
      <div v-if="sseProgress.active" class="sse-banner">
        <div class="sse-meta">
          <span>SSE 实时进度：{{ sseProgress.completed }} / {{ sseProgress.total }}</span>
          <span>
            实时通过率：{{ (sseProgress.passRate * 100).toFixed(1) }}% · L0:{{
              sseProgress.tierCounts.L0 ?? 0
            }}
            / L1:{{ sseProgress.tierCounts.L1 ?? 0 }} / L2:{{ sseProgress.tierCounts.L2 ?? 0 }}
          </span>
        </div>
        <el-progress
          :percentage="
            sseProgress.total ? Math.round((sseProgress.completed / sseProgress.total) * 100) : 0
          "
          :stroke-width="10"
        />
      </div>
    </el-card>

    <el-empty v-if="!report" description="暂无评测批次，点击「发起新评测」体验 40 条黄金测试集回归" />

    <template v-else>
      <!-- KPI Row -->
      <div class="kpi-grid">
        <el-card shadow="never">
          <el-statistic
            title="通过率 (Pass Rate)"
            :value="Number(((report.run.pass_rate ?? 0) * 100).toFixed(1))"
            suffix="%"
          />
        </el-card>
        <el-card shadow="never">
          <div class="kpi-label">Pass@k / Pass^k 稳定率</div>
          <div class="kpi-val">
            {{ ((report.run.pass_at_k_rate ?? report.run.pass_rate ?? 0) * 100).toFixed(1) }}% /
            {{ ((report.run.pass_power_k_rate ?? 0) * 100).toFixed(1) }}%
          </div>
          <div class="kpi-sub">
            标准差 σ = {{ (report.run.cost_breakdown?.score_std ?? 0).toFixed(3) }}
          </div>
        </el-card>
        <el-card shadow="never">
          <div class="kpi-label">质量门禁结论</div>
          <el-tag
            size="large"
            :type="
              report.run.gate_status === 'PASS'
                ? 'success'
                : report.run.gate_status === 'BLOCKED'
                  ? 'danger'
                  : 'info'
            "
            effect="dark"
          >
            {{ report.run.gate_status }}
          </el-tag>
          <div v-if="report.run.cost_breakdown?.flaky_retried_count" class="kpi-sub">
            Flaky 复测: {{ report.run.cost_breakdown.flaky_retried_count }} 条
          </div>
        </el-card>
        <el-card shadow="never">
          <el-statistic
            title="级联裁判节省成本"
            :value="
              Number(
                ((report.run.cost_breakdown?.cascade_saved_ratio ?? 0) * 100).toFixed(1),
              )
            "
            suffix="%"
          />
          <div v-if="report.run.cost_breakdown" class="kpi-sub">
            被测 ${{ report.run.cost_breakdown.target_cost.toFixed(4) }} · 裁判 ${{
              report.run.cost_breakdown.judge_cost.toFixed(4)
            }}
          </div>
        </el-card>
        <el-card shadow="never">
          <div class="kpi-label">P50 / P95 耗时</div>
          <div class="kpi-val">{{ report.latency.p50_ms }}ms / {{ report.latency.p95_ms }}ms</div>
        </el-card>
      </div>

      <!-- Radar + Failure Taxonomy + Diff -->
      <div class="chart-grid">
        <el-card shadow="never">
          <template #header>
            <span>7 维能力基线对比雷达图 ({{ report.run.agent_version }})</span>
          </template>
          <RadarComparisonChart
            :current="report.radar.current"
            :baseline="report.radar.baseline"
            :current-label="report.run.agent_version"
          />
        </el-card>

        <el-card shadow="never">
          <template #header>
            <span>失败归因分布 & 版本 Regression Diff</span>
          </template>
          <div class="sub-section">
            <div class="section-title">失败归因聚类（点击筛选下方明细）</div>
            <div class="tag-cloud">
              <el-tag
                :effect="failureFilter === '' ? 'dark' : 'plain'"
                class="click-tag"
                @click="failureFilter = ''"
              >
                全部 ({{ report.cases.length }})
              </el-tag>
              <el-tag
                v-for="(cnt, cat) in report.failure_taxonomy"
                :key="cat"
                type="danger"
                :effect="failureFilter === String(cat) ? 'dark' : 'plain'"
                class="click-tag"
                @click="failureFilter = String(cat)"
              >
                {{ cat }}: {{ cnt }}
              </el-tag>
            </div>
          </div>

          <div class="sub-section">
            <div class="section-title">
              级联裁判层级命中统计（L0 / L1 / L2）
            </div>
            <div v-if="report.run.cost_breakdown" class="tag-cloud">
              <el-tag type="info">L0 规则: {{ report.run.cost_breakdown.tier_counts.L0 ?? 0 }}</el-tag>
              <el-tag type="success">L1 快模型: {{ report.run.cost_breakdown.tier_counts.L1 ?? 0 }}</el-tag>
              <el-tag type="warning">L2 强仲裁: {{ report.run.cost_breakdown.tier_counts.L2 ?? 0 }}</el-tag>
            </div>
          </div>

          <div class="sub-section">
            <div class="section-title">
              版本 Diff：新增退化 {{ report.diff.regressions.length }} · 已修复
              {{ report.diff.improvements.length }}
            </div>
            <div v-for="reg in report.diff.regressions" :key="reg.case_id" class="diff-item bad">
              <span>[退化] #{{ reg.case_id }} {{ reg.title }}</span>
              <el-button link type="danger" size="small" @click="openTrace(reg.trace_id)">
                查看 Trace
              </el-button>
            </div>
            <div
              v-for="imp in report.diff.improvements.slice(0, 6)"
              :key="imp.case_id"
              class="diff-item good"
            >
              <span>[修复] #{{ imp.case_id }} {{ imp.title }}</span>
              <el-button link type="success" size="small" @click="openTrace(imp.trace_id)">
                查看 Trace
              </el-button>
            </div>
          </div>
        </el-card>
      </div>

      <!-- Case Results Table -->
      <el-card shadow="never">
        <template #header>
          <span>用例执行明细（点击「Trace 溯源」打开瀑布流与证据联动）</span>
        </template>
        <el-table :data="filteredCases" stripe size="small">
          <el-table-column prop="case_id" label="Case ID" width="80" />
          <el-table-column prop="title" label="用例标题" min-width="240" />
          <el-table-column prop="priority" label="优先级" width="75" />
          <el-table-column prop="case_type" label="类型" width="95" />
          <el-table-column prop="trial_index" label="Trial" width="65" />
          <el-table-column label="结果" width="95">
            <template #default="{ row }">
              <el-tag :type="row.status === 'PASSED' ? 'success' : 'danger'" size="small">
                {{ row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="综合分" width="85">
            <template #default="{ row }">
              {{ row.overall_score !== null ? row.overall_score.toFixed(2) : '-' }}
            </template>
          </el-table-column>
          <el-table-column label="红线" width="75">
            <template #default="{ row }">
              <el-tag v-if="row.is_redline_hit" type="danger" effect="dark" size="small">命中</el-tag>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column prop="failure_category" label="失败归因" width="140" />
          <el-table-column prop="latency_ms" label="耗时(ms)" width="90" />
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }">
              <el-button type="primary" link @click="openTrace(row.trace_id)">Trace 溯源</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>

    <!-- Launch Eval Dialog -->
    <el-dialog v-model="showLaunchDialog" title="发起新一轮自动化评测" width="520px">
      <el-form :model="launchForm" label-width="110px">
        <el-form-item label="被测 Agent 版本">
          <el-select v-model="launchForm.agent_version_id" style="width: 100%">
            <el-option
              v-for="v in versions"
              :key="v.id"
              :label="`${v.version_tag} (${v.model_name})`"
              :value="v.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="数据集快照">
          <el-select v-model="launchForm.dataset_version_id" style="width: 100%">
            <el-option
              v-for="opt in datasetVersionOptions"
              :key="opt.id"
              :label="opt.label"
              :value="opt.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="对比基线批次">
          <el-select v-model="launchForm.baseline_run_id" clearable style="width: 100%">
            <el-option
              v-for="r in runs"
              :key="r.id"
              :label="`Run #${r.id} (通过率 ${((r.pass_rate ?? 0) * 100).toFixed(1)}%)`"
              :value="r.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="质量门禁策略">
          <el-select v-model="launchForm.gate_policy_id" clearable style="width: 100%">
            <el-option v-for="g in gates" :key="g.id" :label="g.name" :value="g.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="单用例采样次数">
          <el-input-number v-model="launchForm.trials_per_case" :min="1" :max="5" />
        </el-form-item>
        <el-form-item label="场景评估模板">
          <el-select v-model="launchForm.template_name" style="width: 100%">
            <el-option label="工具执行型客服 (7 维默认)" value="tool_agent_default" />
            <el-option label="问答 / RAG 型" value="qa_rag_default" />
            <el-option label="安全红队对抗专项" value="safety_redteam" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showLaunchDialog = false">取消</el-button>
        <el-button type="primary" @click="handleLaunchRun">开始并发评测</el-button>
      </template>
    </el-dialog>

    <TraceWaterfallDrawer v-model="showTraceDrawer" :trace-id="activeTraceId" />
  </div>
</template>

<style scoped>
.eval-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.toolbar-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.sse-banner {
  margin-top: 14px;
  padding: 10px 14px;
  background: #f0f9ff;
  border-radius: 6px;
}

.sse-meta {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  margin-bottom: 6px;
  color: #0369a1;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 14px;
}

.kpi-label {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 8px;
}

.kpi-val {
  font-size: 20px;
  font-weight: 600;
  color: #0f172a;
}

.kpi-sub {
  margin-top: 6px;
  font-size: 12px;
  color: #64748b;
}

.chart-grid {
  display: grid;
  grid-template-columns: 1fr 1.15fr;
  gap: 16px;
}

.sub-section {
  margin-bottom: 16px;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 8px;
}

.tag-cloud {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.click-tag {
  cursor: pointer;
}

.diff-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 10px;
  border-radius: 6px;
  font-size: 12px;
  margin-bottom: 6px;
}

.diff-item.bad {
  background: #fef2f2;
  color: #991b1b;
}

.diff-item.good {
  background: #f0fdf4;
  color: #166534;
}
</style>
