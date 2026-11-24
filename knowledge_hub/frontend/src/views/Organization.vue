<script setup lang="ts">
import { computed,onMounted,reactive,ref } from 'vue'
import { ElMessage,ElMessageBox } from 'element-plus'
import { Plus, Search, Refresh } from '@element-plus/icons-vue'
import { api } from '../api'
import { useAuth } from '../stores/auth'

type Dept={id:string;name:string;parent_id:string|null;children?:Dept[]}
type Role={id:string;name:string;permission_codes:string[];protected:boolean}
type Person={id:string;username:string;display_name:string;department_id:string;enabled:boolean;role_ids:string[];role_names:string[]}
const auth=useAuth(),tab=ref('users'),query=ref(''),busy=ref(false),error=ref(''),saving=ref(false)
const data=reactive({departments:[] as Dept[],roles:[] as Role[],users:[] as Person[],permissions:[] as {code:string;label:string}[]})
const dialog=ref<''|'user'|'department'|'role'>(''),editing=ref('')
const dialogOpen=computed({get:()=>Boolean(dialog.value),set:(value:boolean)=>{if(!value)dialog.value=''}})
const dialogTitle=computed(()=>(editing.value?'编辑':'新增')+(dialog.value?{user:'用户',department:'部门',role:'角色'}[dialog.value]:''))
const form=reactive({username:'',display_name:'',password:'',department_id:'',role_ids:[] as string[],enabled:true,name:'',parent_id:null as string|null,permission_codes:[] as string[]})
const treeRef=ref()
const departmentTree=computed(()=>{const nodes=new Map(data.departments.map(d=>[d.id,{...d,children:[] as Dept[]}]))
  const roots:Dept[]=[];for(const item of nodes.values()){const parent=item.parent_id?nodes.get(item.parent_id):null;parent?parent.children.push(item):roots.push(item)}return roots})
const filteredUsers=computed(()=>data.users.filter(u=>(u.username+' '+u.display_name).toLowerCase().includes(query.value.toLowerCase())))
const permissionTree=computed(()=>[
  {id:'group-chat',label:'知识与问答',children:data.permissions.filter(p=>p.code.startsWith('knowledge.')||p.code==='chat.ask').map(p=>({id:p.code,label:p.label}))},
  {id:'group-ops',label:'运营管理',children:data.permissions.filter(p=>['faq.review','ops.review','dashboard.view'].includes(p.code)).map(p=>({id:p.code,label:p.label}))},
  {id:'group-admin',label:'系统管理',children:data.permissions.filter(p=>['admin.organization','settings.model'].includes(p.code)).map(p=>({id:p.code,label:p.label}))},
])
function departmentName(id:string){return data.departments.find(d=>d.id===id)?.name||'—'}
// 表格和表单共用后端事实，不在前端维护另一份角色或部门授权规则。
async function load(){busy.value=true;error.value='';try{Object.assign(data,await api('/organization'))}catch(e){error.value=(e as Error).message}finally{busy.value=false}}
function open(kind:'user'|'department'|'role',item?:Person|Dept|Role){editing.value=item?.id||'';Object.assign(form,{username:'',display_name:'',password:'',department_id:'',role_ids:[],enabled:true,name:'',parent_id:null,permission_codes:[]},item||{});form.role_ids=[...form.role_ids];form.permission_codes=[...form.permission_codes];dialog.value=kind}
function initializeTree(){if(dialog.value==='role')treeRef.value?.setCheckedKeys(form.permission_codes)}
async function save(){saving.value=true;try{
  if(dialog.value==='user'&&!editing.value&&Array.from(form.password).length<4){ElMessage.error('初始密码至少4位');return}
  let path='',body:object={}
  if(dialog.value==='user'){path='/users';body={display_name:form.display_name,department_id:form.department_id,role_ids:form.role_ids,...(editing.value?{enabled:form.enabled}:{username:form.username,password:form.password})}}
  if(dialog.value==='department'){path='/departments';body={name:form.name,parent_id:form.parent_id||null}}
  if(dialog.value==='role'){path='/roles';body={name:form.name,permission_codes:(treeRef.value?.getCheckedKeys(true)||[]).filter((id:string)=>!id.startsWith('group-'))}}
  await api(path+(editing.value?'/'+editing.value:''),{method:editing.value?'PUT':'POST',body:JSON.stringify(body)})
  dialog.value='';form.password='';ElMessage.success('已保存');await load()
}catch(e){ElMessage.error((e as Error).message)}finally{saving.value=false}}
async function remove(kind:'departments'|'roles',id:string){try{await ElMessageBox.confirm('仅可删除没有关联记录的条目，确认继续？','删除条目',{confirmButtonText:'删除',cancelButtonText:'取消',type:'warning'});await api('/'+kind+'/'+id,{method:'DELETE'});ElMessage.success('已删除');await load()}catch(e){if(e instanceof Error)ElMessage.error(e.message)}}
onMounted(load)
</script>
<template><section class="page-heading"><div><span class="eyebrow">团队与授权</span><h1>组织与权限</h1><p>维护团队成员、直属部门与功能权限，让共享范围保持清晰。</p></div><el-button :icon="Refresh" :loading="busy" @click="load">刷新</el-button></section>
<el-alert v-if="error" type="error" :title="error" :closable="false" />
<div class="org-layout" v-loading="busy"><section class="panel department-panel"><div class="panel-header"><h2>部门结构</h2><el-button text :icon="Plus" aria-label="新增部门" @click="open('department')" /></div><el-tree :data="departmentTree" node-key="id" default-expand-all :expand-on-click-node="false" :props="{label:'name',children:'children'}"><template #default="{data:node}"><span class="department-node"><span>{{node.name}}</span><el-button text size="small" @click.stop="open('department',node)">编辑</el-button></span></template></el-tree><div class="panel-note">数据权限只匹配直属部门，不自动包含下级部门。</div></section>
<section class="panel organization-main"><el-tabs v-model="tab"><el-tab-pane label="用户账号" name="users"><div class="table-toolbar"><el-input v-model="query" :prefix-icon="Search" placeholder="搜索姓名或账号" clearable /><el-button type="primary" :icon="Plus" @click="open('user')">新增用户</el-button></div><el-table :data="filteredUsers" stripe><el-table-column label="用户" min-width="170"><template #default="{row}"><div class="person-cell"><span class="mini-avatar">{{row.display_name.slice(0,1)}}</span><div><strong>{{row.display_name}}</strong><small>{{row.username}}</small></div></div></template></el-table-column><el-table-column label="直属部门" min-width="95"><template #default="{row}">{{departmentName(row.department_id)}}</template></el-table-column><el-table-column label="角色" min-width="160"><template #default="{row}"><el-tag v-for="name in row.role_names" :key="name" type="info" effect="plain" class="role-tag">{{name}}</el-tag></template></el-table-column><el-table-column label="状态" width="85"><template #default="{row}"><el-tag :type="row.enabled?'success':'info'">{{row.enabled?'启用':'禁用'}}</el-tag></template></el-table-column><el-table-column label="操作" width="75" fixed="right"><template #default="{row}"><el-button link type="primary" @click="open('user',row)">编辑</el-button></template></el-table-column></el-table><div class="table-footer">共 {{filteredUsers.length}} 位成员 · 账号停用后已有登录凭证立即失效</div></el-tab-pane>
<el-tab-pane label="角色与功能权限" name="roles"><div class="table-toolbar"><p class="muted">功能权限决定可执行的操作；知识阅读另由四维授权判断。</p><el-button type="primary" :icon="Plus" @click="open('role')">新增角色</el-button></div><el-table :data="data.roles"><el-table-column prop="name" label="角色" min-width="140"/><el-table-column label="操作权限" min-width="170"><template #default="{row}">{{row.permission_codes.length}} 项</template></el-table-column><el-table-column label="维护" min-width="130"><template #default="{row}"><el-tag v-if="row.protected" type="info">受保护角色</el-tag><template v-else><el-button link type="primary" :disabled="auth.user?.role_ids.includes(row.id)" @click="open('role',row)">编辑</el-button><el-button link type="danger" @click="remove('roles',row.id)">删除</el-button></template></template></el-table-column></el-table><div class="panel-note">受保护角色与本人所属角色不能在此修改，防止自我提权。</div></el-tab-pane></el-tabs></section></div>
<el-dialog v-model="dialogOpen" :title="dialogTitle" width="540px" @opened="initializeTree" @closed="form.password=''">
<el-form label-position="top" @submit.prevent="save"><template v-if="dialog==='user'"><el-form-item label="账号"><el-input v-model="form.username" :disabled="Boolean(editing)" maxlength="64" /></el-form-item><el-form-item label="显示名称"><el-input v-model="form.display_name" maxlength="80" /></el-form-item><el-form-item v-if="!editing" label="初始密码（至少4位）"><el-input v-model="form.password" type="password" show-password autocomplete="new-password" /></el-form-item><el-form-item label="直属部门"><el-select v-model="form.department_id" :disabled="editing===auth.user?.id"><el-option v-for="dept in data.departments" :key="dept.id" :value="dept.id" :label="dept.name" /></el-select></el-form-item><el-form-item label="角色"><el-select v-model="form.role_ids" multiple :disabled="editing===auth.user?.id"><el-option v-for="role in data.roles" :key="role.id" :value="role.id" :label="role.name" /></el-select></el-form-item><el-form-item v-if="editing" label="账号状态"><el-switch v-model="form.enabled" active-text="启用" :disabled="editing===auth.user?.id"/></el-form-item></template>
<template v-if="dialog==='department'"><el-form-item label="部门名称"><el-input v-model="form.name" maxlength="80" /></el-form-item><el-form-item label="上级部门"><el-select v-model="form.parent_id" clearable placeholder="无上级部门"><el-option v-for="dept in data.departments.filter(d=>d.id!==editing)" :key="dept.id" :value="dept.id" :label="dept.name" /></el-select></el-form-item><el-button v-if="editing" type="danger" plain @click="remove('departments',editing).then(()=>dialog='')">删除部门</el-button></template>
<template v-if="dialog==='role'"><el-form-item label="角色名称"><el-input v-model="form.name" maxlength="80" /></el-form-item><el-form-item label="功能操作权限"><el-tree ref="treeRef" :data="permissionTree" show-checkbox node-key="id" default-expand-all :default-checked-keys="form.permission_codes" /></el-form-item></template>
</el-form><template #footer><el-button @click="dialog=''">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存</el-button></template></el-dialog>
</template>
