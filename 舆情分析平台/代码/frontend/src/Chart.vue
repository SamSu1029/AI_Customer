<script setup>
import { ref,onMounted,onBeforeUnmount,watch } from 'vue'
import * as echarts from 'echarts'
const props=defineProps({option:Object})
const el=ref(null);let chart
const resize=()=>chart?.resize()
onMounted(()=>{chart=echarts.init(el.value);chart.setOption(props.option);window.addEventListener('resize',resize)})
watch(()=>props.option,value=>chart?.setOption(value,true),{deep:true})
onBeforeUnmount(()=>{window.removeEventListener('resize',resize);chart?.dispose()})
</script>
<template><div ref="el" class="chart"></div></template>
