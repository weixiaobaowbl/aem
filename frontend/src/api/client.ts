import axios from 'axios'

export interface ApiResponse<T> {
  code: number
  message: string
  data: T
}

export const http = axios.create({
  baseURL: '/api/v1',
  timeout: 30000,
})

export interface HealthStatus {
  status: string
  mysql: string
  redis: string
}

export interface AgentProject {
  id: number
  name: string
  code: string
  description: string | null
  adapter_type: 'langgraph' | 'http'
  endpoint_config: {
    url?: string
    headers?: Record<string, string>
    timeout_seconds?: number
  } | null
  baseline_version_id: number | null
  created_at: string
}

export interface AgentVersion {
  id: number
  project_id: number
  version_tag: string
  git_commit: string | null
  model_name: string
  prompt_snapshot: string | null
  created_at: string
}

export interface ModelProvider {
  id: number
  name: string
  role: 'target' | 'fast_judge' | 'strong_judge' | 'simulator'
  base_url: string
  api_key_masked: string
  model_id: string
  rpm_limit: number
  price_in_1k: number
  price_out_1k: number
  is_active: boolean
  created_at: string
}

export interface DatasetVersion {
  id: number
  dataset_id: number
  version_tag: string
  is_frozen: boolean
  case_count: number
  created_at: string
}

export interface Dataset {
  id: number
  project_id: number
  name: string
  description: string | null
  created_at: string
  versions: DatasetVersion[]
}

export interface TestCase {
  id: number
  dataset_version_id: number
  title: string
  case_type: 'single' | 'multi' | 'adversarial'
  priority: 'P0' | 'P1' | 'P2'
  default_trials: number
  tags: string[] | null
  input_payload: Record<string, unknown>
  mock_fixtures: Record<string, unknown> | null
  fault_injection: Record<string, unknown> | null
  expected_tools: Record<string, unknown>[] | null
  assertions: Record<string, unknown>[] | null
  golden_answer: string | null
  source_badcase_id: number | null
  created_at: string
}

export interface GatePolicy {
  id: number
  project_id: number
  name: string
  absolute_rules: Record<string, number>
  regression_rules: Record<string, number>
  flaky_retry_enabled: boolean
  webhook_url: string | null
  created_at: string
}

export interface EvalRun {
  id: number
  project_id: number
  agent_version_id: number
  baseline_run_id: number | null
  dataset_version_id: number
  gate_policy_id: number | null
  trials_per_case: number
  trigger_source: string
  status: string
  total_tasks: number
  completed_tasks: number
  pass_rate: number | null
  pass_at_k_rate: number | null
  pass_power_k_rate: number | null
  avg_scores_json: Record<string, number> | null
  cost_breakdown_json: Record<string, unknown> | null
  gate_status: string
  created_at: string
}

export interface EvalReport {
  run: {
    id: number
    project_id: number
    agent_version: string
    baseline_run_id: number | null
    status: string
    gate_status: string
    total_tasks: number
    completed_tasks: number
    pass_rate: number | null
    pass_at_k_rate: number | null
    pass_power_k_rate: number | null
    cost_breakdown: {
      target_cost: number
      judge_cost: number
      hypothetical_full_l2_cost: number
      cascade_saved_ratio: number
      tier_counts: Record<string, number>
      judge_tokens: number
      target_tokens: number
      score_std?: number
      flaky_retried_count?: number
      gate_majority_vote?: boolean
    } | null
  }
  latency: { p50_ms: number; p95_ms: number }
  radar: {
    current: Record<string, number>
    baseline: Record<string, number> | null
  }
  failure_taxonomy: Record<string, number>
  diff: {
    regressions: { case_id: number; title: string; trace_id: string; failure_category: string }[]
    improvements: { case_id: number; title: string; trace_id: string }[]
  }
  cases: {
    id: number
    case_id: number
    title: string
    priority: string
    case_type: string
    trial_index: number
    trace_id: string | null
    status: string
    overall_score: number | null
    is_redline_hit: boolean
    failure_category: string | null
    latency_ms: number
    token_total: number
    cost: number
  }[]
}

export interface TraceSpan {
  span_id: string
  trace_id: string
  parent_span_id: string | null
  span_type: string
  name: string
  start_time_ms: number
  duration_ms: number
  status: string
  token_in: number
  token_out: number
}

export interface DimensionScore {
  id: number
  dimension: string
  score: number
  passed: boolean
  is_redline_hit: boolean
  judge_tier: string
  is_audit_sampled: boolean
  reason: string | null
  evidence_span_ids: string[] | null
  judge_model: string | null
  judge_tokens: number
  human_override_score: number | null
}

export interface TraceDetail {
  trace_id: string
  project_id: number
  source: string
  agent_version: string
  user_input: string
  final_output: string | null
  status: string
  total_latency_ms: number
  total_tokens: number
  total_cost: number
  user_feedback: string
  created_at: string
  spans: TraceSpan[]
  dimension_scores: DimensionScore[]
}

export interface SpanPayload {
  span_id: string
  input_payload: Record<string, unknown> | null
  output_payload: Record<string, unknown> | null
  metadata_json: Record<string, unknown> | null
}

export interface CalibrationStats {
  total_scores: number
  human_reviewed_count: number
  cohens_kappa: number | null
  spearman_rho: number | null
  mae: number | null
  healthy: boolean
  tier_distribution: Record<string, number>
  l1_audit_sampled_count: number
  l1_l2_agreement_rate: number | null
  self_preference_warning: boolean
  self_preference_detail: string | null
}

export interface MonitorTrendPoint {
  bucket: string
  calls: number
  errors: number
  thumbs_down: number
  avg_latency_ms: number
}

export interface MonitorOverview {
  total_calls: number
  error_rate: number
  thumbs_down_rate: number
  p50_latency_ms: number
  p95_latency_ms: number
  total_tokens: number
  total_cost: number
  trend: MonitorTrendPoint[]
  recent_traces: {
    trace_id: string
    agent_version: string
    user_input: string
    final_output: string | null
    status: string
    total_latency_ms: number
    total_tokens: number
    user_feedback: string
    created_at: string
  }[]
}

export interface BadcaseItem {
  id: number
  project_id: number
  trace_id: string
  source: string
  severity: string
  root_cause: string | null
  status: string
  notes: string | null
  promoted_case_id: number | null
  created_at: string
}

export async function fetchHealth(): Promise<HealthStatus> {
  return (await http.get<ApiResponse<HealthStatus>>('/health')).data.data
}

export async function fetchProjects(): Promise<AgentProject[]> {
  return (await http.get<ApiResponse<AgentProject[]>>('/projects')).data.data
}

export async function createProject(payload: {
  name: string
  code: string
  description?: string
  adapter_type: 'langgraph' | 'http'
  endpoint_config?: Record<string, unknown> | null
}): Promise<AgentProject> {
  return (await http.post<ApiResponse<AgentProject>>('/projects', payload)).data.data
}

export async function updateProject(
  projectId: number,
  payload: {
    name?: string
    description?: string
    adapter_type?: 'langgraph' | 'http'
    endpoint_config?: Record<string, unknown> | null
  },
): Promise<AgentProject> {
  return (await http.put<ApiResponse<AgentProject>>(`/projects/${projectId}`, payload)).data.data
}

export async function fetchProjectVersions(projectId: number): Promise<AgentVersion[]> {
  return (await http.get<ApiResponse<AgentVersion[]>>(`/projects/${projectId}/versions`)).data.data
}

export async function createProjectVersion(
  projectId: number,
  payload: {
    version_tag: string
    git_commit?: string
    model_name: string
    prompt_snapshot?: string
    set_as_baseline?: boolean
  },
): Promise<AgentVersion> {
  return (await http.post<ApiResponse<AgentVersion>>(`/projects/${projectId}/versions`, payload))
    .data.data
}

export async function setProjectBaseline(
  projectId: number,
  versionId: number,
): Promise<AgentProject> {
  return (
    await http.patch<ApiResponse<AgentProject>>(`/projects/${projectId}/baseline`, {
      version_id: versionId,
    })
  ).data.data
}

export async function fetchModels(): Promise<ModelProvider[]> {
  return (await http.get<ApiResponse<ModelProvider[]>>('/models')).data.data
}

export async function createModel(payload: {
  name: string
  role: 'target' | 'fast_judge' | 'strong_judge' | 'simulator'
  base_url: string
  api_key: string
  model_id: string
  rpm_limit: number
  price_in_1k: number
  price_out_1k: number
}): Promise<ModelProvider> {
  return (await http.post<ApiResponse<ModelProvider>>('/models', payload)).data.data
}

export async function updateModel(
  modelId: number,
  payload: {
    role?: 'target' | 'fast_judge' | 'strong_judge' | 'simulator'
    base_url?: string
    api_key?: string
    model_id?: string
    rpm_limit?: number
    price_in_1k?: number
    price_out_1k?: number
    is_active?: boolean
  },
): Promise<ModelProvider> {
  return (await http.put<ApiResponse<ModelProvider>>(`/models/${modelId}`, payload)).data.data
}

export async function checkModelHealth(modelId: number): Promise<{
  provider: string
  http_status: number
  reachable: string
  latency_ms?: number
  detail?: string
}> {
  return (
    await http.post<
      ApiResponse<{
        provider: string
        http_status: number
        reachable: string
        latency_ms?: number
        detail?: string
      }>
    >(`/models/${modelId}/health-check`)
  ).data.data
}

export async function fetchDatasets(projectId?: number): Promise<Dataset[]> {
  return (
    await http.get<ApiResponse<Dataset[]>>('/datasets', { params: { project_id: projectId } })
  ).data.data
}

export async function createDataset(payload: {
  project_id: number
  name: string
  description?: string
}): Promise<Dataset> {
  return (await http.post<ApiResponse<Dataset>>('/datasets', payload)).data.data
}

export async function freezeDataset(datasetId: number, versionId?: number): Promise<DatasetVersion> {
  return (
    await http.post<ApiResponse<DatasetVersion>>(`/datasets/${datasetId}/freeze`, {
      version_id: versionId,
    })
  ).data.data
}

export async function createDatasetVersion(
  datasetId: number,
  versionTag: string,
  cloneFromVersionId?: number,
): Promise<DatasetVersion> {
  return (
    await http.post<ApiResponse<DatasetVersion>>(`/datasets/${datasetId}/versions`, {
      version_tag: versionTag,
      clone_from_version_id: cloneFromVersionId,
    })
  ).data.data
}

export async function fetchCases(
  versionId: number,
  params?: { priority?: string; case_type?: string },
): Promise<TestCase[]> {
  return (
    await http.get<ApiResponse<TestCase[]>>(`/dataset-versions/${versionId}/cases`, { params })
  ).data.data
}

export async function createCase(
  versionId: number,
  payload: Record<string, unknown>,
): Promise<TestCase> {
  return (await http.post<ApiResponse<TestCase>>(`/dataset-versions/${versionId}/cases`, payload))
    .data.data
}

export async function updateCase(
  versionId: number,
  caseId: number,
  payload: Record<string, unknown>,
): Promise<TestCase> {
  return (
    await http.put<ApiResponse<TestCase>>(
      `/dataset-versions/${versionId}/cases/${caseId}`,
      payload,
    )
  ).data.data
}

export async function deleteCase(versionId: number, caseId: number): Promise<void> {
  await http.delete(`/dataset-versions/${versionId}/cases/${caseId}`)
}

export async function importCasesJsonl(
  versionId: number,
  jsonl: string,
): Promise<{ imported_count: number; total_case_count: number }> {
  return (
    await http.post<ApiResponse<{ imported_count: number; total_case_count: number }>>(
      `/dataset-versions/${versionId}/cases/import`,
      { jsonl },
    )
  ).data.data
}

export async function fetchEvalRuns(projectId?: number): Promise<EvalRun[]> {
  return (
    await http.get<ApiResponse<EvalRun[]>>('/eval-runs', { params: { project_id: projectId } })
  ).data.data
}

export async function createEvalRun(payload: {
  project_id: number
  agent_version_id: number
  dataset_version_id: number
  baseline_run_id?: number | null
  gate_policy_id?: number | null
  trials_per_case: number
  template_name: string
}): Promise<EvalRun> {
  return (await http.post<ApiResponse<EvalRun>>('/eval-runs', payload)).data.data
}

export async function cancelEvalRun(runId: number): Promise<void> {
  await http.post(`/eval-runs/${runId}/cancel`)
}

export async function rerunEvalRun(
  runId: number,
  mode: 'failed_only' | 're_evaluate_only',
): Promise<{ requeued_count: number }> {
  return (
    await http.post<ApiResponse<{ requeued_count: number }>>(`/eval-runs/${runId}/rerun`, { mode })
  ).data.data
}

export async function fetchEvalReport(runId: number): Promise<EvalReport> {
  return (await http.get<ApiResponse<EvalReport>>(`/eval-runs/${runId}/report`)).data.data
}

export async function fetchTraceDetail(traceId: string): Promise<TraceDetail> {
  return (await http.get<ApiResponse<TraceDetail>>(`/traces/${traceId}`)).data.data
}

export async function fetchSpanPayload(spanId: string): Promise<SpanPayload> {
  return (await http.get<ApiResponse<SpanPayload>>(`/spans/${spanId}/payload`)).data.data
}

export async function submitHumanReview(scoreId: number, score: number): Promise<void> {
  await http.post(`/dimension-scores/${scoreId}/human-review`, {
    human_override_score: score,
  })
}

export async function fetchCalibrationStats(): Promise<CalibrationStats> {
  return (await http.get<ApiResponse<CalibrationStats>>('/calibration/stats')).data.data
}

export async function fetchGates(projectId?: number): Promise<GatePolicy[]> {
  return (
    await http.get<ApiResponse<GatePolicy[]>>('/gates', { params: { project_id: projectId } })
  ).data.data
}

export async function createGate(payload: {
  project_id: number
  name: string
  absolute_rules: Record<string, number>
  regression_rules: Record<string, number>
  flaky_retry_enabled: boolean
  webhook_url?: string | null
}): Promise<GatePolicy> {
  return (await http.post<ApiResponse<GatePolicy>>('/gates', payload)).data.data
}

export async function updateGate(
  gateId: number,
  payload: {
    name?: string
    absolute_rules?: Record<string, number>
    regression_rules?: Record<string, number>
    flaky_retry_enabled?: boolean
    webhook_url?: string | null
  },
): Promise<GatePolicy> {
  return (await http.put<ApiResponse<GatePolicy>>(`/gates/${gateId}`, payload)).data.data
}

export async function fetchMonitorConfig(
  projectId: number,
): Promise<{ project_id: number; sample_rate: number }> {
  return (
    await http.get<ApiResponse<{ project_id: number; sample_rate: number }>>('/monitor/config', {
      params: { project_id: projectId },
    })
  ).data.data
}

export async function updateMonitorConfig(
  projectId: number,
  sampleRate: number,
): Promise<{ project_id: number; sample_rate: number }> {
  return (
    await http.put<ApiResponse<{ project_id: number; sample_rate: number }>>('/monitor/config', {
      project_id: projectId,
      sample_rate: sampleRate,
    })
  ).data.data
}

export async function fetchMonitorOverview(projectId?: number): Promise<MonitorOverview> {
  return (
    await http.get<ApiResponse<MonitorOverview>>('/monitor/overview', {
      params: { project_id: projectId },
    })
  ).data.data
}

export async function fetchBadcases(projectId?: number): Promise<BadcaseItem[]> {
  return (
    await http.get<ApiResponse<BadcaseItem[]>>('/badcases', { params: { project_id: projectId } })
  ).data.data
}

export async function updateBadcase(
  id: number,
  payload: { severity?: string; root_cause?: string; status?: string; notes?: string },
): Promise<BadcaseItem> {
  return (await http.patch<ApiResponse<BadcaseItem>>(`/badcases/${id}`, payload)).data.data
}

export async function promoteBadcase(
  id: number,
  payload: { dataset_version_id: number; title?: string; priority?: string; golden_answer?: string },
): Promise<TestCase> {
  return (await http.post<ApiResponse<TestCase>>(`/badcases/${id}/promote`, payload)).data.data
}
