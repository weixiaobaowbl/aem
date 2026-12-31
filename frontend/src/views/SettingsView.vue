<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  checkModelHealth,
  createModel,
  createProject,
  createProjectVersion,
  fetchCalibrationStats,
  fetchModels,
  fetchProjectVersions,
  setProjectBaseline,
  updateModel,
  updateProject,
  type AgentProject,
  type AgentVersion,
  type CalibrationStats,
  type ModelProvider,
} from '@/api/client'
import { useProjectStore } from '@/stores/project'

const projectStore = useProjectStore()
const models = ref<ModelProvider[]>([])
const versions = ref<AgentVersion[]>([])
const calibration = ref<CalibrationStats | null>(null)
const checkingModelId = ref<number | null>(null)

const showProjectDialog = ref(false)
const editingProjectId = ref<number | null>(null)
const showVersionDialog = ref(false)
const showModelDialog = ref(false)
const editingModelId = ref<number | null>(null)

const currentProject = computed(
  () => projectStore.projects.find((p) => p.id === projectStore.currentProjectId) ?? null,
)

const projectForm = reactive({
  name: '',
  code: '',
  description: '',
  adapter_type: 'langgraph' as 'langgraph' | 'http',
  endpoint_url: '',
  endpoint_headers_json: '{"X-AEM-API-Key": "aem-dev-api-key"}',
  endpoint_timeout: 45,
})

const versionForm = reactive({
  version_tag: '',
  git_commit: '',
  model_name: 'demo-ecommerce-llm',
  prompt_snapshot: '',
  set_as_baseline: false,
})

const modelForm = reactive({
  name: '',
  role: 'target' as 'target' | 'fast_judge' | 'strong_judge' | 'simulator',
  base_url: 'https://api.deepseek.com/v1',
  api_key: '',
  model_id: 'deepseek-chat',
  rpm_limit: 60,
  price_in_1k: 0.001,
  price_out_1k: 0.002,
  is_active: true,
})

async function loadData() {
  const [mList, cal] = await Promise.all([fetchModels(), fetchCalibrationStats()])
  models.value = mList
  calibration.value = cal
  if (projectStore.currentProjectId) {
    versions.value = await fetchProjectVersions(projectStore.currentProjectId)
  }
}

function openCreateProject() {
  editingProjectId.value = null
  Object.assign(projectForm, {
    name: '',
    code: '',
    description: '',
    adapter_type: 'http',
    endpoint_url: '',
    endpoint_headers_json: '{"X-AEM-API-Key": "aem-dev-api-key"}',
    endpoint_timeout: 45,
  })
  showProjectDialog.value = true
}

function openEditProject(row: AgentProject) {
  editingProjectId.value = row.id
  const cfg = row.endpoint_config || {}
  Object.assign(projectForm, {
    name: row.name,
    code: row.code,
    description: row.description || '',
    adapter_type: row.adapter_type,
    endpoint_url: cfg.url || '',
    endpoint_headers_json: cfg.headers ? JSON.stringify(cfg.headers, null, 2) : '{"X-AEM-API-Key": "aem-dev-api-key"}',
    endpoint_timeout: cfg.timeout_seconds ?? 45,
  })
  showProjectDialog.value = true
}

async function handleSaveProject() {
  let endpointConfig: Record<string, unknown> | null = null
  if (projectForm.adapter_type === 'http') {
    let headers: Record<string, string> = {}
    if (projectForm.endpoint_headers_json.trim()) {
      try {
        headers = JSON.parse(projectForm.endpoint_headers_json)
      } catch {
        ElMessage.error('HTTP Headers 必须是合法的 JSON 格式')
        return
      }
    }
    endpointConfig = {
      url: projectForm.endpoint_url.trim(),
      headers,
      timeout_seconds: projectForm.endpoint_timeout,
    }
  }

  if (editingProjectId.value === null) {
    await createProject({
      name: projectForm.name,
      code: projectForm.code,
      description: projectForm.description,
      adapter_type: projectForm.adapter_type,
      endpoint_config: endpointConfig,
    })
    ElMessage.success('项目创建成功')
  } else {
    await updateProject(editingProjectId.value, {
      name: projectForm.name,
      description: projectForm.description,
      adapter_type: projectForm.adapter_type,
      endpoint_config: endpointConfig,
    })
    ElMessage.success('项目配置已更新')
  }
  showProjectDialog.value = false
  await projectStore.loadProjects()
}

async function handleCreateVersion() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  await createProjectVersion(pid, {
    version_tag: versionForm.version_tag,
    git_commit: versionForm.git_commit || undefined,
    model_name: versionForm.model_name,
    prompt_snapshot: versionForm.prompt_snapshot || undefined,
    set_as_baseline: versionForm.set_as_baseline,
  })
  ElMessage.success('Agent 版本已创建')
  showVersionDialog.value = false
  versionForm.version_tag = ''
  versionForm.git_commit = ''
  versionForm.prompt_snapshot = ''
  versionForm.set_as_baseline = false
  await projectStore.loadProjects()
  await loadData()
}

async function handleSetBaseline(versionId: number) {
  const pid = projectStore.currentProjectId
  if (!pid) return
  await setProjectBaseline(pid, versionId)
  ElMessage.success('已切换项目基线版本')
  await projectStore.loadProjects()
}

function openCreateModel() {
  editingModelId.value = null
  Object.assign(modelForm, {
    name: '',
    role: 'target',
    base_url: 'https://api.deepseek.com/v1',
    api_key: '',
    model_id: 'deepseek-chat',
    rpm_limit: 60,
    price_in_1k: 0.001,
    price_out_1k: 0.002,
    is_active: true,
  })
  showModelDialog.value = true
}

function openEditModel(row: ModelProvider) {
  editingModelId.value = row.id
  Object.assign(modelForm, {
    name: row.name,
    role: row.role,
    base_url: row.base_url,
    api_key: '',
    model_id: row.model_id,
    rpm_limit: row.rpm_limit,
    price_in_1k: row.price_in_1k,
    price_out_1k: row.price_out_1k,
    is_active: row.is_active,
  })
  showModelDialog.value = true
}

async function handleSaveModel() {
  if (editingModelId.value === null) {
    await createModel({
      name: modelForm.name,
      role: modelForm.role,
      base_url: modelForm.base_url,
      api_key: modelForm.api_key,
      model_id: modelForm.model_id,
      rpm_limit: modelForm.rpm_limit,
      price_in_1k: modelForm.price_in_1k,
      price_out_1k: modelForm.price_out_1k,
    })
    ElMessage.success('模型配置已加密保存')
  } else {
    await updateModel(editingModelId.value, {
      role: modelForm.role,
      base_url: modelForm.base_url,
      api_key: modelForm.api_key || undefined,
      model_id: modelForm.model_id,
      rpm_limit: modelForm.rpm_limit,
      price_in_1k: modelForm.price_in_1k,
      price_out_1k: modelForm.price_out_1k,
      is_active: modelForm.is_active,
    })
    ElMessage.success('模型配置已更新')
  }
  showModelDialog.value = false
  await loadData()
}

async function handleHealthCheck(row: ModelProvider) {
  checkingModelId.value = row.id
  try {
    const res = await checkModelHealth(row.id)
    if (res.reachable === 'ok') {
      ElMessage.success(`${row.name} 连通正常 (${res.latency_ms ?? 0}ms · ${res.detail || 'OK'})`)
    } else {
      ElMessage.error(`${row.name} 连通异常: ${res.detail || `HTTP ${res.http_status}`}`)
    }
  } finally {
    checkingModelId.value = null
  }
}

watch(() => projectStore.currentProjectId, loadData)
onMounted(loadData)
</script>

<template>
  <div class="settings-stack">
    <!-- Judge Calibration Health -->
    <el-card v-if="calibration" shadow="never">
      <template #header>
        <div class="card-header">
          <span>裁判人机一致性校准看板（Cohen's Kappa · Spearman · L1/L2 审计）</span>
          <el-tag :type="calibration.healthy ? 'success' : 'danger'">
            {{ calibration.healthy ? '裁判健康' : '建议调优 Judge Prompt' }}
          </el-tag>
        </div>
      </template>
      <el-alert
        v-if="calibration.self_preference_warning"
        type="warning"
        :title="calibration.self_preference_detail || '检测到被测模型与强裁判同源风险'"
        show-icon
        :closable="false"
        style="margin-bottom: 14px"
      />
      <div class="cal-grid">
        <el-statistic title="总评估维度数" :value="calibration.total_scores" />
        <el-statistic title="人工复核样本数" :value="calibration.human_reviewed_count" />
        <el-statistic
          title="Cohen's Kappa"
          :value="calibration.cohens_kappa !== null ? calibration.cohens_kappa : 0"
          :precision="3"
        />
        <el-statistic
          title="Spearman 相关系数"
          :value="calibration.spearman_rho !== null ? calibration.spearman_rho : 0"
          :precision="3"
        />
        <el-statistic
          title="评分误差 MAE"
          :value="calibration.mae !== null ? calibration.mae : 0"
          :precision="3"
        />
        <el-statistic
          title="L1/L2 抽检一致率"
          :value="
            calibration.l1_l2_agreement_rate !== null
              ? Number((calibration.l1_l2_agreement_rate * 100).toFixed(1))
              : 0
          "
          suffix="%"
        />
      </div>
    </el-card>

    <!-- Projects & Versions -->
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>被测 Agent 项目与版本管理</span>
          <div>
            <el-button @click="showVersionDialog = true">新增当前项目版本</el-button>
            <el-button type="primary" @click="openCreateProject">新建项目</el-button>
          </div>
        </div>
      </template>
      <el-table :data="projectStore.projects" stripe size="small">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="name" label="项目名称" min-width="180" />
        <el-table-column prop="code" label="项目标识" width="150" />
        <el-table-column prop="adapter_type" label="接入模式" width="100" />
        <el-table-column label="HTTP 评测地址" min-width="220">
          <template #default="{ row }">
            <span>{{ row.endpoint_config?.url || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="说明" min-width="160" />
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEditProject(row)">编辑</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="currentProject" class="sub-block">
        <div class="sub-title">当前项目版本快照 ({{ currentProject.name }})</div>
        <el-table :data="versions" stripe size="small">
          <el-table-column prop="version_tag" label="版本号" width="160" />
          <el-table-column prop="model_name" label="绑定模型" width="180" />
          <el-table-column prop="git_commit" label="Git Commit" width="130" />
          <el-table-column label="基线状态" width="120">
            <template #default="{ row }">
              <el-tag
                v-if="currentProject.baseline_version_id === row.id"
                type="success"
                size="small"
              >
                当前基线
              </el-tag>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="130">
            <template #default="{ row }">
              <el-button
                v-if="currentProject.baseline_version_id !== row.id"
                link
                type="primary"
                @click="handleSetBaseline(row.id)"
              >
                设为基线
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-card>

    <!-- Model Pool -->
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>模型池与分层裁判配置</span>
          <el-button type="primary" @click="openCreateModel">新增模型</el-button>
        </div>
      </template>
      <el-table :data="models" stripe size="small">
        <el-table-column prop="name" label="名称" width="160" />
        <el-table-column prop="role" label="角色层级" width="120" />
        <el-table-column prop="model_id" label="Model ID" width="160" />
        <el-table-column prop="base_url" label="Endpoint" min-width="170" />
        <el-table-column prop="api_key_masked" label="API Key" width="130" />
        <el-table-column prop="rpm_limit" label="RPM" width="75" />
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-tag :type="row.is_active ? 'success' : 'info'" size="small">
              {{ row.is_active ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEditModel(row)">编辑</el-button>
            <el-button
              link
              type="success"
              :loading="checkingModelId === row.id"
              @click="handleHealthCheck(row)"
            >
              连通性测试
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog
      v-model="showProjectDialog"
      :title="editingProjectId === null ? '新建被测 Agent 项目' : '编辑被测 Agent 项目'"
      width="540px"
    >
      <el-form :model="projectForm" label-width="110px">
        <el-form-item label="项目名称">
          <el-input v-model="projectForm.name" placeholder="例如：智能电商售后客服" />
        </el-form-item>
        <el-form-item label="项目标识">
          <el-input
            v-model="projectForm.code"
            :disabled="editingProjectId !== null"
            placeholder="例如：ecommerce-bot"
          />
        </el-form-item>
        <el-form-item label="接入模式">
          <el-select v-model="projectForm.adapter_type" style="width: 100%">
            <el-option label="本地 LangGraph 托管" value="langgraph" />
            <el-option label="标准契约 HTTP 黑盒" value="http" />
          </el-select>
        </el-form-item>
        <template v-if="projectForm.adapter_type === 'http'">
          <el-form-item label="HTTP 接口 URL">
            <el-input
              v-model="projectForm.endpoint_url"
              placeholder="例如：http://host.docker.internal:8083/agent-api/agents/aem/invoke"
            />
          </el-form-item>
          <el-form-item label="Headers JSON">
            <el-input
              v-model="projectForm.endpoint_headers_json"
              type="textarea"
              :rows="2"
              placeholder='{"X-AEM-API-Key": "aem-dev-api-key"}'
            />
          </el-form-item>
          <el-form-item label="超时时间(秒)">
            <el-input-number v-model="projectForm.endpoint_timeout" :min="5" :max="180" />
          </el-form-item>
        </template>
        <el-form-item label="描述">
          <el-input v-model="projectForm.description" type="textarea" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showProjectDialog = false">取消</el-button>
        <el-button type="primary" @click="handleSaveProject">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showVersionDialog" title="新增 Agent 版本快照" width="520px">
      <el-form :model="versionForm" label-width="110px">
        <el-form-item label="版本号">
          <el-input v-model="versionForm.version_tag" placeholder="例如：v1.2-tuned" />
        </el-form-item>
        <el-form-item label="绑定模型名">
          <el-input v-model="versionForm.model_name" />
        </el-form-item>
        <el-form-item label="Git Commit">
          <el-input v-model="versionForm.git_commit" placeholder="可选" />
        </el-form-item>
        <el-form-item label="Prompt 快照">
          <el-input v-model="versionForm.prompt_snapshot" type="textarea" :rows="4" />
        </el-form-item>
        <el-form-item label="设为项目基线">
          <el-switch v-model="versionForm.set_as_baseline" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showVersionDialog = false">取消</el-button>
        <el-button type="primary" @click="handleCreateVersion">保存版本</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="showModelDialog"
      :title="editingModelId === null ? '新增模型配置' : '编辑模型配置'"
      width="540px"
    >
      <el-form :model="modelForm" label-width="110px">
        <el-form-item label="名称">
          <el-input
            v-model="modelForm.name"
            :disabled="editingModelId !== null"
            placeholder="例如：deepseek-fast-judge"
          />
        </el-form-item>
        <el-form-item label="角色层级">
          <el-select v-model="modelForm.role" style="width: 100%">
            <el-option label="被测模型 (target)" value="target" />
            <el-option label="L1 轻量裁判 (fast_judge)" value="fast_judge" />
            <el-option label="L2 强力仲裁 (strong_judge)" value="strong_judge" />
            <el-option label="多轮用户模拟器 (simulator)" value="simulator" />
          </el-select>
        </el-form-item>
        <el-form-item label="Base URL">
          <el-input v-model="modelForm.base_url" />
        </el-form-item>
        <el-form-item label="Model ID">
          <el-input v-model="modelForm.model_id" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input
            v-model="modelForm.api_key"
            show-password
            :placeholder="editingModelId !== null ? '留空表示不修改' : '请输入 API Key'"
          />
        </el-form-item>
        <el-form-item label="RPM 限流">
          <el-input-number v-model="modelForm.rpm_limit" :min="1" :max="10000" />
        </el-form-item>
        <el-form-item label="输入/输出单价">
          <div style="display: flex; gap: 10px">
            <el-input-number v-model="modelForm.price_in_1k" :min="0" :step="0.0005" :precision="4" />
            <el-input-number v-model="modelForm.price_out_1k" :min="0" :step="0.0005" :precision="4" />
          </div>
        </el-form-item>
        <el-form-item v-if="editingModelId !== null" label="启用状态">
          <el-switch v-model="modelForm.is_active" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showModelDialog = false">取消</el-button>
        <el-button type="primary" @click="handleSaveModel">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.settings-stack {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.cal-grid {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: 12px;
}

.sub-block {
  margin-top: 16px;
}

.sub-title {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 8px;
}
</style>
