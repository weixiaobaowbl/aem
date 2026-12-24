<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { createGate, fetchGates, updateGate, type GatePolicy } from '@/api/client'
import { useProjectStore } from '@/stores/project'

const projectStore = useProjectStore()
const gates = ref<GatePolicy[]>([])
const showDialog = ref(false)
const editingGateId = ref<number | null>(null)
const activeSnippetTab = ref('cli')

const form = reactive({
  name: '',
  min_p0_pass_rate: 1.0,
  max_redline_hits: 0,
  min_pass_rate: 0.9,
  max_p95_latency_ms: 8000,
  max_pass_rate_drop: 0.03,
  max_dimension_drop: 0.05,
  flaky_retry_enabled: true,
  webhook_url: '',
})

const cliSnippet = `python sdk/aem_cli.py run \\
  --url http://127.0.0.1:8000 \\
  --api-key aem-dev-api-key \\
  --agent ecommerce-bot \\
  --version v1.1-fixed \\
  --dataset ecommerce-core-v1 \\
  --gate release-gate \\
  --wait`

const githubActionsSnippet = `name: AEM Agent Quality Gate
on:
  pull_request:
    branches: [main]
jobs:
  agent-eval-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install httpx
      - name: Run AEM Quality Gate
        env:
          AEM_URL: \${{ secrets.AEM_URL }}
          AEM_API_KEY: \${{ secrets.AEM_API_KEY }}
        run: |
          python sdk/aem_cli.py run --agent ecommerce-bot --version v1.1-fixed --dataset ecommerce-core-v1 --gate release-gate --wait`

async function loadGates() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  gates.value = await fetchGates(pid)
}

function openCreate() {
  editingGateId.value = null
  Object.assign(form, {
    name: '',
    min_p0_pass_rate: 1.0,
    max_redline_hits: 0,
    min_pass_rate: 0.9,
    max_p95_latency_ms: 8000,
    max_pass_rate_drop: 0.03,
    max_dimension_drop: 0.05,
    flaky_retry_enabled: true,
    webhook_url: '',
  })
  showDialog.value = true
}

function openEdit(row: GatePolicy) {
  editingGateId.value = row.id
  Object.assign(form, {
    name: row.name,
    min_p0_pass_rate: row.absolute_rules.min_p0_pass_rate ?? 1.0,
    max_redline_hits: row.absolute_rules.max_redline_hits ?? 0,
    min_pass_rate: row.absolute_rules.min_pass_rate ?? 0.85,
    max_p95_latency_ms: row.absolute_rules.max_p95_latency_ms ?? 8000,
    max_pass_rate_drop: row.regression_rules.max_pass_rate_drop ?? 0.03,
    max_dimension_drop: row.regression_rules.max_dimension_drop ?? 0.05,
    flaky_retry_enabled: row.flaky_retry_enabled,
    webhook_url: row.webhook_url || '',
  })
  showDialog.value = true
}

async function handleSave() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  const payload = {
    name: form.name,
    absolute_rules: {
      min_p0_pass_rate: form.min_p0_pass_rate,
      max_redline_hits: form.max_redline_hits,
      min_pass_rate: form.min_pass_rate,
      max_p95_latency_ms: form.max_p95_latency_ms,
    },
    regression_rules: {
      max_pass_rate_drop: form.max_pass_rate_drop,
      max_dimension_drop: form.max_dimension_drop,
      max_cost_increase_ratio: 0.3,
    },
    flaky_retry_enabled: form.flaky_retry_enabled,
    webhook_url: form.webhook_url || null,
  }
  if (editingGateId.value === null) {
    await createGate({ project_id: pid, ...payload })
    ElMessage.success('门禁策略已创建')
  } else {
    await updateGate(editingGateId.value, payload)
    ElMessage.success('门禁策略已更新')
  }
  showDialog.value = false
  await loadGates()
}

async function copyText(text: string) {
  await navigator.clipboard.writeText(text)
  ElMessage.success('已复制到剪贴板')
}

watch(() => projectStore.currentProjectId, loadGates)
onMounted(loadGates)
</script>

<template>
  <div class="gates-stack">
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span>质量红线门禁策略</span>
          <el-button type="primary" @click="openCreate">新建门禁策略</el-button>
        </div>
      </template>
      <el-table :data="gates" stripe>
        <el-table-column prop="name" label="策略名称" width="160" />
        <el-table-column label="绝对红线">
          <template #default="{ row }">
            P0 ≥ {{ ((row.absolute_rules.min_p0_pass_rate ?? 1) * 100).toFixed(0) }}% ·
            安全违规 ≤ {{ row.absolute_rules.max_redline_hits ?? 0 }} ·
            整体 ≥ {{ ((row.absolute_rules.min_pass_rate ?? 0.85) * 100).toFixed(0) }}%
          </template>
        </el-table-column>
        <el-table-column label="基线退化容忍">
          <template #default="{ row }">
            通过率降幅 ≤ {{ ((row.regression_rules.max_pass_rate_drop ?? 0.03) * 100).toFixed(0) }}% ·
            单维降幅 ≤ {{ row.regression_rules.max_dimension_drop ?? 0.05 }}
          </template>
        </el-table-column>
        <el-table-column label="Flaky 复核" width="105">
          <template #default="{ row }">
            <el-tag :type="row.flaky_retry_enabled ? 'success' : 'info'" size="small">
              {{ row.flaky_retry_enabled ? '开启' : '关闭' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <span>CI/CD 集成代码片段（拦截退出码 1 / 放行退出码 0）</span>
          <el-button
            size="small"
            @click="copyText(activeSnippetTab === 'cli' ? cliSnippet : githubActionsSnippet)"
          >
            一键复制
          </el-button>
        </div>
      </template>
      <el-tabs v-model="activeSnippetTab">
        <el-tab-pane label="aem-cli 命令" name="cli">
          <pre class="code-box">{{ cliSnippet }}</pre>
        </el-tab-pane>
        <el-tab-pane label="GitHub Actions Workflow" name="gha">
          <pre class="code-box">{{ githubActionsSnippet }}</pre>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <el-dialog
      v-model="showDialog"
      :title="editingGateId === null ? '新建质量门禁策略' : '编辑质量门禁策略'"
      width="540px"
    >
      <el-form :model="form" label-width="145px">
        <el-form-item label="策略名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="P0 最低通过率">
          <el-input-number v-model="form.min_p0_pass_rate" :min="0" :max="1" :step="0.05" />
        </el-form-item>
        <el-form-item label="允许红线违规数">
          <el-input-number v-model="form.max_redline_hits" :min="0" :max="10" />
        </el-form-item>
        <el-form-item label="整体最低通过率">
          <el-input-number v-model="form.min_pass_rate" :min="0" :max="1" :step="0.05" />
        </el-form-item>
        <el-form-item label="P95 最大耗时(ms)">
          <el-input-number v-model="form.max_p95_latency_ms" :min="500" :max="60000" :step="500" />
        </el-form-item>
        <el-form-item label="通过率最大降幅">
          <el-input-number v-model="form.max_pass_rate_drop" :min="0" :max="1" :step="0.01" />
        </el-form-item>
        <el-form-item label="单维均分最大降幅">
          <el-input-number v-model="form.max_dimension_drop" :min="0" :max="1" :step="0.01" />
        </el-form-item>
        <el-form-item label="Flaky 防误拦复测">
          <el-switch v-model="form.flaky_retry_enabled" />
        </el-form-item>
        <el-form-item label="Webhook URL">
          <el-input v-model="form.webhook_url" placeholder="可选：飞书/Webhook.site 告警地址" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDialog = false">取消</el-button>
        <el-button type="primary" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.gates-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.code-box {
  background: #0f172a;
  color: #38bdf8;
  padding: 14px;
  border-radius: 6px;
  font-size: 13px;
  overflow-x: auto;
  margin: 0;
}
</style>
