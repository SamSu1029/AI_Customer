<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use } from 'echarts/core'
import type { ComposeOption, EChartsType } from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import type { BarSeriesOption, LineSeriesOption } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import type { GridComponentOption, LegendComponentOption, TooltipComponentOption } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

type ChartOptions = ComposeOption<BarSeriesOption | LineSeriesOption | GridComponentOption | LegendComponentOption | TooltipComponentOption>
const props = defineProps<{
  label: string
  categories: string[]
  series: { name: string; values: (number | null)[] }[]
  kind: 'line' | 'bar'
}>()
const element = ref<HTMLDivElement>()
let chart: EChartsType | undefined
let bounds: ResizeObserver | undefined

function render() {
  const option: ChartOptions = {
    animation: false,
    grid: { left: 54, right: 22, top: 38, bottom: 38 },
    legend: { top: 0 },
    tooltip: { trigger: 'axis', renderMode: 'richText' },
    xAxis: { type: 'category', data: props.categories, axisLabel: { hideOverlap: true } },
    yAxis: { type: 'value', min: 0 },
    series: props.series.map(item => ({
      type: props.kind, name: item.name, data: item.values,
    })),
  }
  chart?.setOption(option, { notMerge: true })
}

onMounted(() => {
  if (!element.value) return
  chart = init(element.value)
  bounds = new ResizeObserver(() => chart?.resize())
  bounds.observe(element.value)
  render()
})
watch(() => [props.categories, props.series, props.kind], render)
onBeforeUnmount(() => { bounds?.disconnect(); chart?.dispose() })
</script>

<template><div ref="element" class="dashboard-chart" role="img" :aria-label="label" /></template>

<style scoped>
.dashboard-chart{width:100%;height:230px;min-width:0;margin-top:12px}
</style>
