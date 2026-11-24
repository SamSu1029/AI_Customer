<script setup lang="ts">
import { onMounted,ref } from 'vue'
import { Check, Close, Refresh, User, Lock, OfficeBuilding } from '@element-plus/icons-vue'
import { api } from '../api'
import { useAuth } from '../stores/auth'
const auth=useAuth(),items=ref<{id:string;label:string;allowed:boolean}[]>([]),error=ref(''),busy=ref(false)
async function load(){busy.value=true;error.value='';try{await auth.refresh();items.value=(await api('/access/examples')).items}catch(e){error.value=(e as Error).message}finally{busy.value=false}}
onMounted(load)
</script>
<template><section class="page-heading"><div><span class="eyebrow">身份与访问</span><h1>我的访问权限</h1><p>了解当前身份，以及不同共享规则如何影响你的访问。</p></div><el-button @click="load" :loading="busy" :icon="Refresh">刷新身份</el-button></section><el-alert v-if="error" :title="error" type="error" :closable="false" />
<div class="summary-grid"><div class="summary-card"><span class="summary-icon"><el-icon><User /></el-icon></span><div><small>当前账号</small><strong>{{auth.user?.username}}</strong></div></div><div class="summary-card"><span class="summary-icon teal"><el-icon><OfficeBuilding /></el-icon></span><div><small>所属角色</small><strong>{{auth.user?.role_names.join('、')}}</strong></div></div><div class="summary-card"><span class="summary-icon purple"><el-icon><Lock /></el-icon></span><div><small>已授予功能</small><strong>{{auth.user?.permissions.length}} <span class="count-label">项操作权限</span></strong></div></div></div>
<section class="panel"><div class="panel-header"><div><h2>四维访问规则</h2><p>系统管理员可访问全部有效知识；其余用户满足全局、直属部门、角色、个人任一授权即可访问。</p></div><el-tag type="info" effect="plain">合成权限样例</el-tag></div><div class="access-grid"><article v-for="item in items" :key="item.id" class="access-card"><div class="access-icon" :class="{allowed:item.allowed}"><el-icon><Check v-if="item.allowed"/><Close v-else/></el-icon></div><div><h3>{{item.label}}</h3><p>{{item.allowed?'当前身份符合这项规则':'当前身份不符合这项规则'}}</p></div><el-tag :type="item.allowed?'success':'info'" effect="light">{{item.allowed?'允许':'拒绝'}}</el-tag></article></div><div class="panel-note">这些是身份判定样例。知识中心与智能问答将在完成独立迁移后开放。</div></section>
</template>

