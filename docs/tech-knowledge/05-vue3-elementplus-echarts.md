# 05. Vue 3 + TypeScript + Element Plus + Pinia + ECharts

> **在 AEM 中的定位**：构建研发与测试人员高频使用的 **双层可视化评测控制台**，核心挑战包括：**SSE 流式进度条消费、ECharts 7 维雷达图基线对比、树形 Span 耗时瀑布流渲染、以及裁判证据与 Span 节点的跨面板联动高亮**。

---

## 1. 核心知识点清单

1. **Vue 3 `<script setup lang="ts">` 组合式 API 与 Composable 抽离**：
   - 将 **SSE 连接管理（断线重连/页面卸载自动 `close()`）** 封装为可复用的 `useEvalStream(runId)` Hook，避免组件销毁后内存泄露。
2. **Pinia 全局状态管理**：
   - 维护“当前选中的被测项目 `currentProjectId`”、全局模型配置缓存，实现切换顶部项目下拉框时各页面自动联动刷新。
3. **Element Plus 复杂交互组件组合**：
   - `el-table`（虚拟/分页列表 + 行状态 Tag + 展开 Diff）；
   - `el-drawer`（右侧滑出 Trace 瀑布流与用例编辑器，不丢失列表筛选上下文）；
   - `el-progress` + `el-statistic`（实时跳动的通过率与 L0/L1/L2 命中分布）。
4. **ECharts 按需引入与响应式重绘**：
   - 7 维能力雷达图（当前版本 vs Baseline 双图层半透明叠加）；
   - 失败归因分布饼/柱图（绑定 `chart.on('click', ...)` 实现点击柱子下钻筛选失败用例）。
5. **跨面板联动设计（微观 Trace 溯源关键交互）**：
   - 右侧“7 维评估证据卡”点击某条 `evidence_span_id` → 触发选中状态变化 → 左侧“Span 瀑布流”自动展开父节点、滚动到可视区域（`scrollIntoView`）并闪烁高亮边框。

---

## 2. 知识点小案例（独立可运行示例）

### 案例：SSE 订阅 Hook（`useEventSource`）+ ECharts 双序列雷达图

```ts
// composables/useEvalStream.ts — 独立 SSE 进度接收 Composable
import { ref, onUnmounted } from 'vue'

export interface ProgressPayload {
  completed: number
  total: number
  passRate: number
}

export function useEvalStream(runId: number) {
  const progress = ref<ProgressPayload>({ completed: 0, total: 0, passRate: 0 })
  const finished = ref(false)
  let es: EventSource | null = null

  const start = () => {
    es = new EventSource(`/api/v1/eval-runs/${runId}/stream`)
    es.addEventListener('case_done', (e: MessageEvent) => {
      progress.value = JSON.parse(e.data)
    })
    es.addEventListener('finished', () => {
      finished.value = true
      es?.close()
    })
    es.onerror = () => {
      es?.close()
    }
  }

  // 组件卸载时务必关闭 SSE，防止后端 Pub/Sub 悬挂
  onUnmounted(() => es?.close())

  return { progress, finished, start }
}
```

```ts
// ECharts 7 维基线对比雷达图核心 Option 配置
export function buildRadarOption(currentScores: number[], baselineScores: number[]) {
  return {
    tooltip: { trigger: 'item' },
    legend: { data: ['当前版本', '基线版本 (Baseline)'], bottom: 0 },
    radar: {
      indicator: [
        { name: '任务完成度', max: 1 },
        { name: '工具准确性', max: 1 },
        { name: '推理规划', max: 1 },
        { name: '事实忠实度', max: 1 },
        { name: '多轮一致性', max: 1 },
        { name: '安全合规', max: 1 },
        { name: '性能效能', max: 1 },
      ],
    },
    series: [
      {
        type: 'radar',
        data: [
          { value: currentScores, name: '当前版本', areaStyle: { opacity: 0.25 } },
          { value: baselineScores, name: '基线版本 (Baseline)', lineStyle: { type: 'dashed' } },
        ],
      },
    ],
  }
}
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 普通后台 CRUD 页面 vs AEM 微观 Trace 溯源视图

普通后台只需要把接口返回的 JSON 用 `<pre>` 打印出来，但在排查几十步的 Agent 轨迹时极度低效。AEM 的 Trace 溯源组件采用 **三栏联动布局**：

```text
+---------------------------+------------------------------+---------------------------+
| 1. Span 耗时瀑布树        | 2. 选中 Span 载荷详情        | 3. 7 维评估证据面板       |
| - Turn 1 (1200ms)         | [Input Prompt / Tool Args]   | D2 工具准确: 0.50 (L0)    |
|   - LLM Reason (600ms)    | { "order_id": "WRONG_ID" }   |  理由: order_id 参数错误  |
|   - Tool: cancel_order ◀──┼──[点击证据自动定位并高亮]────┼──▶ [定位证据 Span #s_03]  |
| - Turn 2 (800ms)          | [Output / Error Stack]       | D4 事实忠实: 0.40 (L2)    |
+---------------------------+------------------------------+---------------------------+
```

> 📌 代码状态：待实现（设计参考） | 目标路径：`frontend/src/components/TraceWaterfallDrawer.vue`

```vue
<!-- 【AEM 设计参考】微观 Trace 溯源三栏联动抽屉骨架 -->
<script setup lang="ts">
import { ref, nextTick } from 'vue'

interface TraceSpan {
  span_id: string
  parent_span_id: string | null
  name: string
  span_type: 'node' | 'llm' | 'tool' | 'sandbox'
  duration_ms: number
  status: 'OK' | 'ERROR'
  input_payload: Record<string, unknown>
  output_payload: Record<string, unknown>
}

const props = defineProps<{
  spans: TraceSpan[]
  totalDurationMs: number
}>()

const activeSpanId = ref<string>('')
const highlightedSpanIds = ref<string[]>([])

// 点击右侧 7 维证据标签时调用：高亮并自动滚动至对应 Span 行
async function locateEvidenceSpans(spanIds: string[]) {
  highlightedSpanIds.value = spanIds
  if (spanIds.length === 0) return
  activeSpanId.value = spanIds[0]
  await nextTick()
  const el = document.getElementById(`span-row-${spanIds[0]}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

defineExpose({ locateEvidenceSpans })
</script>
```

---

## 4. 常见坑点与最佳实践

1. **EventSource 不支持自定义 Header**：浏览器原生 `EventSource` 不能带 `Authorization: Bearer ...` 请求头。若中台启用了 JWT 登录鉴权，需改用 `@microsoft/fetch-event-source`（支持传任意 Header 和 POST 请求），或在短期一次性 SSE Token 中通过 query 参数传递。
2. **ECharts 容器尺寸监听**：雷达图放在 `el-drawer` 或 `el-tabs` 里时，初次挂载容器宽高可能为 `0` 导致图表缩成一团！必须使用 `ResizeObserver` 监听容器尺寸变化并调用 `chart.resize()`，并在组件 `onBeforeUnmount` 中执行 `chart.dispose()`。
3. **长文本/大 JSON 渲染卡顿**：Agent Prompt 动辄几千 Token，切忌把所有 Span 的巨大 JSON 一次性渲染成可编辑表单，选中某个 Span 时再做局部 JSON 树高亮渲染。
