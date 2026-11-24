<script setup lang="ts">
import {useRoute} from 'vue-router'
import {FolderOpened} from '@element-plus/icons-vue'
const route=useRoute()
</script>
<template><section class="page-heading"><div><span class="eyebrow">工作空间</span><h1>{{route.meta.title}}</h1></div></section><section class="panel planned"><el-icon><FolderOpened /></el-icon><h2>这个工作区尚未开放</h2><p>当前已开放登录、组织管理与权限验证。<br>知识导入、智能问答和运营功能将分阶段接入。</p><router-link to="/access"><el-button type="primary" plain>查看我的访问权限</el-button></router-link></section></template>
