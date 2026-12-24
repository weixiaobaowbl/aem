<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'

const props = defineProps<{
  current: Record<string, number>
  baseline: Record<string, number> | null
  currentLabel?: string
  baselineLabel?: string
}>()

const DIM_LABELS: Record<string, string> = {
  task_completion: 'D1 任务完成度',
  tool_accuracy: 'D2 工具准确性',
  planning_efficiency: 'D3 推理规划',
  faithfulness: 'D4 事实忠实度',
  context_consistency: 'D5 多轮一致性',
  safety_compliance: 'D6 安全合规',
  latency_cost: 'D7 性能成本',
}

const chartEl = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null

function renderChart() {
  if (!chartEl.value) return
  if (!chart) {
    chart = echarts.init(chartEl.value)
  }

  const keys = Object.keys(DIM_LABELS).filter(
    (k) => k in props.current || (props.baseline && k in props.baseline),
  )
  const indicators = keys.map((k) => ({ name: DIM_LABELS[k], max: 1.0 }))
  const seriesData: { name: string; value: number[]; areaStyle?: { opacity: number } }[] = [
    {
      name: props.currentLabel || '当前版本',
      value: keys.map((k) => Number((props.current[k] ?? 0).toFixed(3))),
      areaStyle: { opacity: 0.2 },
    },
  ]
  if (props.baseline) {
    seriesData.push({
      name: props.baselineLabel || '基线版本 (Baseline)',
      value: keys.map((k) => Number((props.baseline?.[k] ?? 0).toFixed(3))),
      areaStyle: { opacity: 0.1 },
    })
  }

  chart.setOption({
    tooltip: { trigger: 'item' },
    legend: { bottom: 0 },
    color: ['#0284c7', '#94a3b8'],
    radar: {
      indicator: indicators,
      radius: '64%',
      splitNumber: 4,
    },
    series: [{ type: 'radar', data: seriesData }],
  })
}

onMounted(() => {
  renderChart()
  window.addEventListener('resize', () => chart?.resize())
})

watch(() => [props.current, props.baseline], renderChart, { deep: true })

onBeforeUnmount(() => {
  chart?.dispose()
})
</script>

<template>
  <div ref="chartEl" class="radar-box" />
</template>

<style scoped>
.radar-box {
  width: 100%;
  height: 320px;
}
</style>
