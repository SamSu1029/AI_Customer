<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api, ApiError } from '../api'
import { formatTime, operationError } from '../operationsUi'

type Usage = 'chat' | 'vision' | 'rerank'
type ModelConfig = { usage: Usage; model: string; base_url: string; has_api_key: boolean; version: number; updated_at: string | null }
const tab = ref<Usage>('chat')
const current = ref<ModelConfig | null>(null)
const form = ref({ model: '', base_url: '', api_key: '' })
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const conflict = ref(false)
let request: AbortController | undefined
const addressChanged = computed(() => form.value.base_url.trim().replace(/\/+$/, '') !== current.value?.base_url)
const needsKey = computed(() => !!current.value && (addressChanged.value || !current.value.has_api_key))
const canSave = computed(() => !!current.value && !loading.value && !saving.value && !conflict.value
  && !!form.value.model.trim() && !!form.value.base_url.trim() && (!needsKey.value || !!form.value.api_key))

function show(config: ModelConfig) {
  current.value = config
  form.value = { model: config.model, base_url: config.base_url, api_key: '' }
}

async function load() {
  request?.abort()
  const controller = new AbortController()
  request = controller
  loading.value = true
  error.value = ''
  conflict.value = false
  current.value = null
  form.value = { model: '', base_url: '', api_key: '' }
  try {
    const config = await api<ModelConfig>('/model-configs/' + tab.value, { signal: controller.signal })
    if (!controller.signal.aborted) show(config)
  } catch (reason) {
    if (!controller.signal.aborted) error.value = operationError(reason, true)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

async function save() {
  if (!canSave.value || !current.value) return
  saving.value = true
  error.value = ''
  try {
    const { model, base_url, api_key } = form.value
    const config = await api<ModelConfig>('/model-configs/' + tab.value, {
      method: 'PUT', body: JSON.stringify({
        model: model.trim(), base_url: base_url.trim(), expected_version: current.value.version,
        ...(api_key ? { api_key } : {}),
      }),
    })
    show(config)
    ElMessage.success('模型配置已保存')
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) conflict.value = true
    error.value = operationError(reason)
  } finally {
    form.value.api_key = ''
    saving.value = false
  }
}

watch(tab, load)
onMounted(load)
onUnmounted(() => { request?.abort(); form.value.api_key = '' })
</script>

<template>
  <section class="page-heading"><div><h1>模型配置</h1></div></section>
  <section class="panel model-panel">
    <el-tabs v-model="tab" :before-leave="() => !saving" aria-label="模型用途">
      <el-tab-pane name="chat" label="问答模型" /><el-tab-pane name="vision" label="视觉模型" /><el-tab-pane name="rerank" label="重排模型" />
    </el-tabs>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <el-button v-if="(!current && !loading)||conflict" text @click="load">重新读取配置</el-button>
    <p v-else-if="loading" class="muted">正在读取配置…</p>
    <template v-if="current">
      <div class="config-status">
        <el-tag :type="current.has_api_key?'success':'info'">{{current.has_api_key?'已配置密钥':'尚未配置密钥'}}</el-tag>
        <span class="muted">{{current.updated_at?'更新于 '+formatTime(current.updated_at):'当前使用环境配置'}}</span>
      </div>
      <el-form label-position="top" :disabled="saving" @submit.prevent="save">
        <el-form-item label="模型名称"><el-input v-model="form.model" maxlength="200" /></el-form-item>
        <el-form-item label="服务基础地址"><el-input v-model="form.base_url" maxlength="1000" placeholder="https://example.com/v1" /></el-form-item>
        <el-form-item label="新密钥" :required="needsKey">
          <el-input v-model="form.api_key" type="password" autocomplete="new-password" maxlength="4096"
            :placeholder="needsKey?'请输入此服务的新密钥':'留空沿用现有密钥'" />
        </el-form-item>
        <p v-if="addressChanged" class="muted">更换服务地址时需同时填写新密钥。</p>
        <div class="config-actions">
          <el-button :disabled="saving" @click="load">刷新配置</el-button>
          <el-button type="primary" native-type="submit" :disabled="!canSave" :loading="saving">保存</el-button>
        </div>
      </el-form>
    </template>
  </section>
</template>

<style scoped>
.model-panel{padding:16px 24px 24px;max-width:720px}
.config-status,.config-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:12px 0}
.config-actions .el-button{margin-left:0}
</style>
