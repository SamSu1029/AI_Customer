<script setup lang="ts">
import { computed, ref } from 'vue'

type Principal = { id: string; name: string }
type Department = Principal & { parent_id?: string | null }
type DepartmentNode = Department & { children: DepartmentNode[] }
type Grant = { kind: 'global' | 'department' | 'role' | 'user'; subject_id: string | null }
type Principals = { departments: Department[]; roles: Principal[]; users: Principal[] }
const props = defineProps<{ principals: Principals; grants: Grant[]; saving: boolean }>()
const emit = defineEmits<{ close: []; save: [grants: Grant[]] }>()

function selectedIds(kind: Grant['kind']) {
  return props.grants.filter(grant => grant.kind === kind).flatMap(grant => grant.subject_id ?? [])
}

const global = ref(props.grants.some(grant => grant.kind === 'global'))
const departmentIds = ref(selectedIds('department'))
const roleIds = ref(selectedIds('role'))
const userIds = ref(selectedIds('user'))
const hasHierarchy = computed(() => props.principals.departments.every(department => department.parent_id !== undefined))

function withCurrentGrants<T extends Principal>(options: T[], ids: string[]) {
  const knownIds = new Set(options.map(option => option.id))
  return [...options, ...ids.filter(id => !knownIds.has(id)).map(id => ({ id, name: id }))]
}

const departmentOptions = computed(() => withCurrentGrants(props.principals.departments, selectedIds('department')))
const roleOptions = computed(() => withCurrentGrants(props.principals.roles, selectedIds('role')))
const userOptions = computed(() => withCurrentGrants(props.principals.users, selectedIds('user')))
const departmentTree = computed(() => {
  const nodes = new Map<string, DepartmentNode>(
    departmentOptions.value.map(department => [department.id, { ...department, children: [] }]),
  )
  const roots: DepartmentNode[] = []
  for (const node of nodes.values()) {
    const parent = node.parent_id ? nodes.get(node.parent_id) : undefined
    if (parent) parent.children.push(node)
    else roots.push(node)
  }
  return roots
})
const selection = computed<Grant[]>(() => [
  ...(global.value ? [{ kind: 'global', subject_id: null } as const] : []),
  ...departmentIds.value.map(subject_id => ({ kind: 'department' as const, subject_id })),
  ...roleIds.value.map(subject_id => ({ kind: 'role' as const, subject_id })),
  ...userIds.value.map(subject_id => ({ kind: 'user' as const, subject_id })),
])
</script>

<template>
  <el-dialog :model-value="true" title="阅读授权" width="min(600px, 94vw)" :show-close="!saving"
    :close-on-click-modal="!saving" :close-on-press-escape="!saving" @update:model-value="(value: boolean) => { if (!value) emit('close') }">
    <p class="muted">满足任意一项即可阅读。部门授权仅匹配直属成员，父部门和子部门需分别选择。</p>
    <el-form label-position="top" class="grant-fields" :disabled="saving">
      <el-form-item label="全局">
        <el-checkbox v-model="global">授权全员</el-checkbox>
      </el-form-item>
      <el-form-item label="部门">
        <el-tree-select v-if="hasHierarchy" v-model="departmentIds" :data="departmentTree"
          node-key="id" :props="{ label: 'name', children: 'children' }" multiple filterable clearable
          check-strictly show-checkbox :render-after-expand="false" placeholder="选择直属部门" />
        <el-select v-else v-model="departmentIds" multiple filterable clearable placeholder="选择直属部门">
          <el-option v-for="item in departmentOptions" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="角色">
        <el-select v-model="roleIds" multiple filterable clearable placeholder="选择角色">
          <el-option v-for="item in roleOptions" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="个人">
        <el-select v-model="userIds" multiple filterable clearable placeholder="选择个人">
          <el-option v-for="item in userOptions" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
      </el-form-item>
    </el-form>
    <p v-if="!selection.length" class="muted">未配置阅读授权。</p>
    <p v-if="selection.length > 100" class="grant-error">最多可保存 100 项授权。</p>
    <template #footer>
      <el-button :disabled="saving" @click="emit('close')">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="selection.length > 100" @click="emit('save', selection)">保存授权</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.grant-fields{margin-top:16px}
.grant-error{color:var(--el-color-danger)}
</style>
