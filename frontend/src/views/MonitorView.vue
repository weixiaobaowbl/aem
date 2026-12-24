<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { ElMessage } from 'element-plus'
import {
  fetchBadcases,
  fetchDatasets,
  fetchMonitorConfig,
  fetchMonitorOverview,
  promoteBadcase,
  updateBadcase,
  updateMonitorConfig,
  type BadcaseItem,
  type Dataset,
  type MonitorOverview,
} from '@/api/client'
import TraceWaterfallDrawer from '@/components/TraceWaterfallDrawer.vue'
import { useProjectStore } from '@/stores/project'

const projectStore = useProjectStore()
const overview = ref<MonitorOverview | null>(null)
const badcases = ref<BadcaseItem[]>([])
const datasets = ref<Dataset[]>([])
const sampleRatePct = ref(10)

const trendChartEl = ref<HTMLDivElement | null>(null)
let trendChart: echarts.ECharts | null = null

const showTraceDrawer = ref(false)
const activeTraceId = ref<string | null>(null)
const showPromoteDialog = ref(false)
const promotingBadcaseId = ref<number | null>(null)

const promoteForm = reactive({
  dataset_version_id: null as number | null,
  title: '',
  priority: 'P0',
  golden_answer: '',
})

const draftDatasetVersions = computed(() =>
  datasets.value.flatMap((d) =>
    d.versions
      .filter((v) => !v.is_frozen)
      .map((v) => ({ id: v.id, label: `${d.name} · ${v.version_tag}` })),
  ),
)

function renderTrendChart() {
  if (!trendChartEl.value || !overview.value) return
  if (!trendChart) {
    trendChart = echarts.init(trendChartEl.value)
  }
  const pts = overview.value.trend || []
  trendChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { bottom: 0 },
    grid: { top: 20, left: 45, right: 50, bottom: 38 },
    xAxis: { type: 'category', data: pts.map((p) => p.bucket) },
    yAxis: [
      { type: 'value', name: '次数' },
      { type: 'value', name: '延迟(ms)' },
    ],
    series: [
      { name: '调用量', type: 'bar', data: pts.map((p) => p.calls), itemStyle: { color: '#38bdf8' } },
      { name: '点踩数', type: 'bar', data: pts.map((p) => p.thumbs_down), itemStyle: { color: '#f97316' } },
      { name: '报错数', type: 'bar', data: pts.map((p) => p.errors), itemStyle: { color: '#ef4444' } },
      {
        name: '平均延迟(ms)',
        type: 'line',
        yAxisIndex: 1,
        smooth: true,
        data: pts.map((p) => p.avg_latency_ms),
        itemStyle: { color: '#0f172a' },
      },
    ],
  })
}

async function loadData() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  const [ov, bc, ds, cfg] = await Promise.all([
    fetchMonitorOverview(pid),
    fetchBadcases(pid),
    fetchDatasets(pid),
    fetchMonitorConfig(pid),
  ])
  overview.value = ov
  badcases.value = bc
  datasets.value = ds
  sampleRatePct.value = Math.round(cfg.sample_rate * 100)
  await nextTick()
  renderTrendChart()
}

async function handleSaveSampleRate() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  await updateMonitorConfig(pid, sampleRatePct.value / 100)
  ElMessage.success(`线上正常流量抽样质检比例已更新为 ${sampleRatePct.value}%`)
}

function openTrace(traceId: string) {
  activeTraceId.value = traceId
  showTraceDrawer.value = true
}

function openPromote(item: BadcaseItem) {
  promotingBadcaseId.value = item.id
  promoteForm.title = `[生产回流 #${item.id}] ${item.root_cause || '线上异常回归'}`
  promoteForm.priority = item.severity
  promoteForm.dataset_version_id = draftDatasetVersions.value[0]?.id ?? null
  showPromoteDialog.value = true
}

async function handlePromote() {
  if (!promotingBadcaseId.value || !promoteForm.dataset_version_id) {
    ElMessage.warning('请选择目标草稿态数据集版本')
    return
  }
  const tc = await promoteBadcase(promotingBadcaseId.value, {
    dataset_version_id: promoteForm.dataset_version_id,
    title: promoteForm.title,
    priority: promoteForm.priority,
    golden_answer: promoteForm.golden_answer || undefined,
  })
  ElMessage.success(`已自动提取脱敏 Mock Fixtures 并生成用例 #${tc.id}`)
  showPromoteDialog.value = false
  await loadData()
}

async function handleMarkInProgress(item: BadcaseItem) {
  await updateBadcase(item.id, { status: 'IN_PROGRESS' })
  ElMessage.success('状态已更新为修复中')
  await loadData()
}

watch(() => projectStore.currentProjectId, loadData)
onMounted(loadData)
onBeforeUnmount(() => trendChart?.dispose())
</script>

<template>
  <div class="monitor-stack">
    <div v-if="overview" class="kpi-grid">
      <el-card shadow="never">
        <el-statistic title="线上采集会话数" :value="overview.total_calls" />
      </el-card>
      <el-card shadow="never">
        <el-statistic
          title="线上错误率"
          :value="Number((overview.error_rate * 100).toFixed(1))"
          suffix="%"
        />
      </el-card>
      <el-card shadow="never">
        <el-statistic
          title="用户点踩率"
          :value="Number((overview.thumbs_down_rate * 100).toFixed(1))"
          suffix="%"
        />
      </el-card>
      <el-card shadow="never">
        <el-statistic title="P95 延迟 (ms)" :value="overview.p95_latency_ms" />
      </el-card>
      <el-card shadow="never">
        <el-statistic
          title="Badcase 待闭环"
          :value="badcases.filter((b) => b.status !== 'CLOSED').length"
        />
      </el-card>
    </div>

    <!-- Trend Chart + Online Sampling Config -->
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span>生产指标趋势（调用量 / 点踩 / 报错 / 平均延迟）</span>
          <div class="sample-ctl">
            <span>正常流量抽样质检比例：</span>
            <el-input-number v-model="sampleRatePct" :min="0" :max="100" :step="5" size="small" />
            <span>%</span>
            <el-button size="small" type="primary" plain @click="handleSaveSampleRate">
              保存抽样配置
            </el-button>
          </div>
        </div>
      </template>
      <div v-if="overview && overview.trend.length" ref="trendChartEl" class="trend-chart" />
      <el-empty v-else description="暂无生产趋势数据，可运行 scripts/simulate_prod.py 上报演示流量" />
    </el-card>

    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span>Badcase 异常池（线上点踩 / 自动质检 / 离线红线 · 一键转 Mock 用例）</span>
          <el-button @click="loadData">刷新数据</el-button>
        </div>
      </template>
      <el-table :data="badcases" stripe size="small">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="severity" label="级别" width="75">
          <template #default="{ row }">
            <el-tag :type="row.severity === 'P0' ? 'danger' : 'warning'" size="small">
              {{ row.severity }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="source" label="来源" width="120" />
        <el-table-column prop="root_cause" label="自动归因" width="150" />
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column prop="notes" label="巡检说明" min-width="220" />
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openTrace(row.trace_id)">查看脱敏 Trace</el-button>
            <el-button
              v-if="row.status === 'OPEN'"
              link
              type="warning"
              @click="handleMarkInProgress(row)"
            >
              分诊修复
            </el-button>
            <el-button
              v-if="!row.promoted_case_id"
              link
              type="success"
              @click="openPromote(row)"
            >
              一键转正用例
            </el-button>
            <el-tag v-else size="small" type="success">已转 #{{ row.promoted_case_id }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card v-if="overview" shadow="never">
      <template #header><span>最近生产上报 Trace（PII 自动脱敏）</span></template>
      <el-table :data="overview.recent_traces" stripe size="small">
        <el-table-column prop="trace_id" label="Trace ID" width="180" />
        <el-table-column prop="agent_version" label="版本" width="120" />
        <el-table-column prop="user_input" label="脱敏用户输入" min-width="240" />
        <el-table-column prop="user_feedback" label="用户反馈" width="95" />
        <el-table-column prop="total_latency_ms" label="耗时(ms)" width="90" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button link type="primary" @click="openTrace(row.trace_id)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="showPromoteDialog" title="一键转正为回归测试用例" width="500px">
      <el-form :model="promoteForm" label-width="110px">
        <el-form-item label="目标草稿数据集">
          <el-select v-model="promoteForm.dataset_version_id" style="width: 100%">
            <el-option
              v-for="opt in draftDatasetVersions"
              :key="opt.id"
              :label="opt.label"
              :value="opt.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="用例标题"><el-input v-model="promoteForm.title" /></el-form-item>
        <el-form-item label="优先级">
          <el-select v-model="promoteForm.priority" style="width: 100%">
            <el-option label="P0" value="P0" />
            <el-option label="P1" value="P1" />
            <el-option label="P2" value="P2" />
          </el-select>
        </el-form-item>
        <el-form-item label="期望参考答案">
          <el-input v-model="promoteForm.golden_answer" type="textarea" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showPromoteDialog = false">取消</el-button>
        <el-button type="primary" @click="handlePromote">提取 Mock Fixtures 并转正</el-button>
      </template>
    </el-dialog>

    <TraceWaterfallDrawer v-model="showTraceDrawer" :trace-id="activeTraceId" />
  </div>
</template>

<style scoped>
.monitor-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 14px;
}

.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.sample-ctl {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.trend-chart {
  width: 100%;
  height: 250px;
}
</style>
