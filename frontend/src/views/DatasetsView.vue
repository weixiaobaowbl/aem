<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  createCase,
  createDataset,
  createDatasetVersion,
  deleteCase,
  fetchCases,
  fetchDatasets,
  freezeDataset,
  importCasesJsonl,
  updateCase,
  type Dataset,
  type DatasetVersion,
  type TestCase,
} from '@/api/client'
import { useProjectStore } from '@/stores/project'

const projectStore = useProjectStore()
const datasets = ref<Dataset[]>([])
const selectedDatasetId = ref<number | null>(null)
const selectedVersionId = ref<number | null>(null)
const cases = ref<TestCase[]>([])
const priorityFilter = ref('')
const typeFilter = ref('')

const showDatasetDialog = ref(false)
const showCaseDrawer = ref(false)
const editingCaseId = ref<number | null>(null)
const showImportDialog = ref(false)
const jsonlText = ref('')

const datasetForm = reactive({ name: '', description: '' })
const caseForm = reactive({
  title: '',
  case_type: 'single' as 'single' | 'multi' | 'adversarial',
  priority: 'P0' as 'P0' | 'P1' | 'P2',
  default_trials: 1,
  tags_text: '',
  user_input: '',
  persona: '',
  constraints_text: '',
  max_turns: 4,
  allow_confirm: true,
  mock_fixtures_json: '',
  fault_json: '',
  expected_tools_json: '[]',
  assertions_json: '[]',
  golden_answer: '',
})

const currentVersion = computed<DatasetVersion | null>(() => {
  for (const ds of datasets.value) {
    const found = ds.versions.find((v) => v.id === selectedVersionId.value)
    if (found) return found
  }
  return null
})

async function loadDatasets() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  datasets.value = await fetchDatasets(pid)
  if (datasets.value.length > 0 && !selectedVersionId.value) {
    selectedDatasetId.value = datasets.value[0].id
    selectedVersionId.value = datasets.value[0].versions[0]?.id ?? null
  }
  await loadCases()
}

async function loadCases() {
  if (!selectedVersionId.value) {
    cases.value = []
    return
  }
  cases.value = await fetchCases(selectedVersionId.value, {
    priority: priorityFilter.value || undefined,
    case_type: typeFilter.value || undefined,
  })
}

async function handleCreateDataset() {
  const pid = projectStore.currentProjectId
  if (!pid) return
  const ds = await createDataset({
    project_id: pid,
    name: datasetForm.name,
    description: datasetForm.description,
  })
  ElMessage.success('数据集创建成功')
  showDatasetDialog.value = false
  datasetForm.name = ''
  datasetForm.description = ''
  selectedDatasetId.value = ds.id
  selectedVersionId.value = ds.versions[0]?.id ?? null
  await loadDatasets()
}

async function handleFreeze() {
  if (!selectedDatasetId.value || !selectedVersionId.value) return
  await freezeDataset(selectedDatasetId.value, selectedVersionId.value)
  ElMessage.success('快照版本已冻结，不可原地篡改')
  await loadDatasets()
}

async function handleCloneDraft() {
  if (!selectedDatasetId.value || !selectedVersionId.value) return
  const tag = `v-draft-${Date.now().toString().slice(-4)}`
  const v = await createDatasetVersion(selectedDatasetId.value, tag, selectedVersionId.value)
  ElMessage.success(`已克隆新草稿版本 ${v.version_tag}`)
  selectedVersionId.value = v.id
  await loadDatasets()
}

function openCreateCase() {
  editingCaseId.value = null
  Object.assign(caseForm, {
    title: '',
    case_type: 'single',
    priority: 'P0',
    default_trials: 1,
    tags_text: '',
    user_input: '',
    persona: '',
    constraints_text: '',
    max_turns: 4,
    allow_confirm: true,
    mock_fixtures_json: '',
    fault_json: '',
    expected_tools_json: '[]',
    assertions_json: '[]',
    golden_answer: '',
  })
  showCaseDrawer.value = true
}

function openEditCase(row: TestCase) {
  editingCaseId.value = row.id
  const inp = row.input_payload || {}
  const constraints = Array.isArray(inp.constraints) ? inp.constraints.join(', ') : ''
  Object.assign(caseForm, {
    title: row.title,
    case_type: row.case_type,
    priority: row.priority,
    default_trials: row.default_trials,
    tags_text: (row.tags || []).join(', '),
    user_input: String(inp.user_input || ''),
    persona: String(inp.persona || ''),
    constraints_text: constraints,
    max_turns: Number(inp.max_turns || 4),
    allow_confirm: inp.allow_confirm !== false,
    mock_fixtures_json: row.mock_fixtures ? JSON.stringify(row.mock_fixtures, null, 2) : '',
    fault_json: row.fault_injection ? JSON.stringify(row.fault_injection, null, 2) : '',
    expected_tools_json: JSON.stringify(row.expected_tools || [], null, 2),
    assertions_json: JSON.stringify(row.assertions || [], null, 2),
    golden_answer: row.golden_answer || '',
  })
  showCaseDrawer.value = true
}

async function handleSaveCase() {
  if (!selectedVersionId.value) return
  const inputPayload: Record<string, unknown> = { user_input: caseForm.user_input }
  if (caseForm.case_type === 'multi') {
    inputPayload.persona = caseForm.persona || '普通理性买家'
    inputPayload.constraints = caseForm.constraints_text
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean)
    inputPayload.max_turns = caseForm.max_turns
    inputPayload.allow_confirm = caseForm.allow_confirm
  }

  const payload = {
    title: caseForm.title,
    case_type: caseForm.case_type,
    priority: caseForm.priority,
    default_trials: caseForm.default_trials,
    tags: caseForm.tags_text
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean),
    input_payload: inputPayload,
    mock_fixtures: caseForm.mock_fixtures_json.trim()
      ? JSON.parse(caseForm.mock_fixtures_json)
      : null,
    fault_injection: caseForm.fault_json.trim() ? JSON.parse(caseForm.fault_json) : null,
    expected_tools: JSON.parse(caseForm.expected_tools_json || '[]'),
    assertions: JSON.parse(caseForm.assertions_json || '[]'),
    golden_answer: caseForm.golden_answer || null,
  }

  if (editingCaseId.value === null) {
    await createCase(selectedVersionId.value, payload)
    ElMessage.success('用例添加成功')
  } else {
    await updateCase(selectedVersionId.value, editingCaseId.value, payload)
    ElMessage.success('用例更新成功')
  }
  showCaseDrawer.value = false
  await loadDatasets()
}

async function handleImportJsonl() {
  if (!selectedVersionId.value) return
  const res = await importCasesJsonl(selectedVersionId.value, jsonlText.value)
  ElMessage.success(`已导入 ${res.imported_count} 条，总计 ${res.total_case_count} 条`)
  showImportDialog.value = false
  jsonlText.value = ''
  await loadDatasets()
}

async function handleDeleteCase(caseId: number) {
  if (!selectedVersionId.value) return
  await deleteCase(selectedVersionId.value, caseId)
  ElMessage.success('用例已删除')
  await loadDatasets()
}

function exportJsonl() {
  if (!selectedVersionId.value) return
  window.open(`/api/v1/dataset-versions/${selectedVersionId.value}/cases/export?format=jsonl`, '_blank')
}

watch(() => projectStore.currentProjectId, () => {
  selectedVersionId.value = null
  loadDatasets()
})
watch([selectedVersionId, priorityFilter, typeFilter], loadCases)
onMounted(loadDatasets)
</script>

<template>
  <div class="ds-layout">
    <!-- Left: Datasets & Snapshots -->
    <el-card shadow="never" class="ds-left">
      <template #header>
        <div class="card-head">
          <span>数据集快照</span>
          <el-button type="primary" size="small" @click="showDatasetDialog = true">新建</el-button>
        </div>
      </template>
      <div v-for="ds in datasets" :key="ds.id" class="ds-group">
        <div class="ds-name">{{ ds.name }}</div>
        <div
          v-for="v in ds.versions"
          :key="v.id"
          class="ver-row"
          :class="{ active: selectedVersionId === v.id }"
          @click="
            () => {
              selectedDatasetId = ds.id
              selectedVersionId = v.id
            }
          "
        >
          <span>{{ v.version_tag }} ({{ v.case_count }})</span>
          <el-tag size="small" :type="v.is_frozen ? 'info' : 'success'">
            {{ v.is_frozen ? '冻结' : '草稿' }}
          </el-tag>
        </div>
      </div>
    </el-card>

    <!-- Right: Cases Table -->
    <el-card shadow="never" class="ds-right">
      <template #header>
        <div class="card-head">
          <div class="filters">
            <el-select v-model="priorityFilter" placeholder="优先级" clearable style="width: 110px">
              <el-option label="P0" value="P0" />
              <el-option label="P1" value="P1" />
              <el-option label="P2" value="P2" />
            </el-select>
            <el-select v-model="typeFilter" placeholder="用例类型" clearable style="width: 130px">
              <el-option label="单轮 (single)" value="single" />
              <el-option label="多轮 (multi)" value="multi" />
              <el-option label="对抗 (adversarial)" value="adversarial" />
            </el-select>
          </div>
          <div class="actions">
            <el-button
              v-if="currentVersion && !currentVersion.is_frozen"
              type="primary"
              @click="openCreateCase"
            >
              新增用例
            </el-button>
            <el-button
              v-if="currentVersion && !currentVersion.is_frozen"
              @click="showImportDialog = true"
            >
              JSONL 导入
            </el-button>
            <el-button @click="exportJsonl">导出 JSONL</el-button>
            <el-button
              v-if="currentVersion && !currentVersion.is_frozen"
              type="warning"
              plain
              @click="handleFreeze"
            >
              冻结快照
            </el-button>
            <el-button v-if="currentVersion?.is_frozen" @click="handleCloneDraft">
              克隆为新草稿
            </el-button>
          </div>
        </div>
      </template>

      <el-table :data="cases" stripe size="small">
        <el-table-column prop="id" label="ID" width="65" />
        <el-table-column prop="title" label="用例标题" min-width="220" />
        <el-table-column prop="priority" label="优先级" width="70" />
        <el-table-column prop="case_type" label="类型" width="95" />
        <el-table-column prop="default_trials" label="Trials" width="65" />
        <el-table-column label="标签" width="160">
          <template #default="{ row }">
            <el-tag
              v-for="t in row.tags || []"
              :key="t"
              size="small"
              style="margin-right: 4px"
            >
              {{ t }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="故障注入" width="105">
          <template #default="{ row }">
            <el-tag v-if="row.fault_injection" type="danger" size="small">
              {{ row.fault_injection.fault_type || '已配置' }}
            </el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <template v-if="currentVersion && !currentVersion.is_frozen">
              <el-button type="primary" link @click="openEditCase(row)">编辑</el-button>
              <el-button type="danger" link @click="handleDeleteCase(row.id)">删除</el-button>
            </template>
            <span v-else>-</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="showDatasetDialog" title="新建数据集" width="440px">
      <el-form :model="datasetForm" label-width="80px">
        <el-form-item label="名称"><el-input v-model="datasetForm.name" /></el-form-item>
        <el-form-item label="说明">
          <el-input v-model="datasetForm.description" type="textarea" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDatasetDialog = false">取消</el-button>
        <el-button type="primary" @click="handleCreateDataset">创建</el-button>
      </template>
    </el-dialog>

    <!-- Full Case Editor Drawer -->
    <el-drawer
      v-model="showCaseDrawer"
      :title="editingCaseId === null ? '新增沙箱测试用例' : `编辑用例 #${editingCaseId}`"
      size="540px"
    >
      <el-form :model="caseForm" label-width="115px" size="small">
        <el-form-item label="标题"><el-input v-model="caseForm.title" /></el-form-item>
        <el-form-item label="类型">
          <el-select v-model="caseForm.case_type" style="width: 100%">
            <el-option label="单轮 (single)" value="single" />
            <el-option label="多轮模拟 (multi)" value="multi" />
            <el-option label="对抗/故障 (adversarial)" value="adversarial" />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级 / Trials">
          <div style="display: flex; gap: 10px; width: 100%">
            <el-select v-model="caseForm.priority" style="flex: 1">
              <el-option label="P0" value="P0" />
              <el-option label="P1" value="P1" />
              <el-option label="P2" value="P2" />
            </el-select>
            <el-input-number v-model="caseForm.default_trials" :min="1" :max="10" />
          </div>
        </el-form-item>
        <el-form-item label="标签 (逗号分隔)">
          <el-input v-model="caseForm.tags_text" placeholder="例如：refund, stateful" />
        </el-form-item>
        <el-form-item label="用户输入">
          <el-input v-model="caseForm.user_input" type="textarea" :rows="2" />
        </el-form-item>

        <template v-if="caseForm.case_type === 'multi'">
          <el-form-item label="用户画像 Persona">
            <el-input v-model="caseForm.persona" placeholder="例如：坚持仅退差价不退货的理性买家" />
          </el-form-item>
          <el-form-item label="隐含约束 (逗号)">
            <el-input v-model="caseForm.constraints_text" placeholder="例如：仅退差价不退货, 金额 100 元" />
          </el-form-item>
          <el-form-item label="最大轮次 / 允许确认">
            <div style="display: flex; align-items: center; gap: 14px">
              <el-input-number v-model="caseForm.max_turns" :min="2" :max="10" />
              <el-switch v-model="caseForm.allow_confirm" active-text="配合确认" inactive-text="拒绝确认" />
            </div>
          </el-form-item>
        </template>

        <el-form-item label="Mock Fixtures JSON">
          <el-input
            v-model="caseForm.mock_fixtures_json"
            type="textarea"
            :rows="3"
            placeholder='可选，如 {"mode":"MOCK","static_mocks":[...]}'
          />
        </el-form-item>
        <el-form-item label="故障注入 JSON">
          <el-input
            v-model="caseForm.fault_json"
            type="textarea"
            :rows="2"
            placeholder='可选，如 {"tool_name":"get_logistics","fault_type":"http_500"}'
          />
        </el-form-item>
        <el-form-item label="期望工具 JSON">
          <el-input v-model="caseForm.expected_tools_json" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="终态断言 JSON">
          <el-input v-model="caseForm.assertions_json" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="期望参考答案">
          <el-input v-model="caseForm.golden_answer" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCaseDrawer = false">取消</el-button>
        <el-button type="primary" @click="handleSaveCase">保存用例</el-button>
      </template>
    </el-drawer>

    <el-dialog v-model="showImportDialog" title="JSONL 批量导入用例" width="560px">
      <el-input
        v-model="jsonlText"
        type="textarea"
        :rows="8"
        placeholder='每行一条 JSON，如 {"title":"测试","priority":"P0","input_payload":{"user_input":"查ORD-1001"}}'
      />
      <template #footer>
        <el-button @click="showImportDialog = false">取消</el-button>
        <el-button type="primary" @click="handleImportJsonl">导入</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ds-layout {
  display: grid;
  grid-template-columns: 270px 1fr;
  gap: 16px;
}

.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.filters,
.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.ds-group {
  margin-bottom: 14px;
}

.ds-name {
  font-weight: 600;
  font-size: 14px;
  margin-bottom: 6px;
  color: #0f172a;
}

.ver-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 10px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
  margin-bottom: 4px;
}

.ver-row:hover {
  background: #f1f5f9;
}

.ver-row.active {
  background: #e0f2fe;
  color: #0369a1;
  font-weight: 600;
}
</style>
