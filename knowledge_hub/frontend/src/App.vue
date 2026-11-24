<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowDown, Collection, ChatDotRound, DataAnalysis, Setting, Lock, Files, List, Operation } from '@element-plus/icons-vue'
import { useAuth } from './stores/auth'
import { api } from './api'
import { ElMessage } from 'element-plus'
const auth=useAuth(), route=useRoute(), router=useRouter()
const passwordDialog = ref(false)
const passwordForm = reactive({ current: '', next: '', confirmation: '' })
const passwordError = ref('')
const changingPassword = ref(false)
const links=computed(()=>[
  {path:'/access',label:'我的访问权限',icon:Lock},
  {path:'/knowledge',label:'知识中心',icon:Collection},
  {path:'/chat',label:'智能问答',icon:ChatDotRound,p:'chat.ask'},
  {path:'/operations',label:'知识运营',icon:Files,visible:auth.has('ops.review')||auth.has('faq.review')},
  {path:'/dashboard',label:'运营看板',icon:DataAnalysis,p:'dashboard.view'},
  {path:'/audit',label:'运营审计',icon:List,visible:auth.isSystemAdmin},
  {path:'/settings/models',label:'模型配置',icon:Operation,visible:auth.isSystemAdmin},
  {path:'/settings/organization',label:'组织与权限',icon:Setting,p:'admin.organization'},
].filter(x=>x.visible!==false&&(!x.p||auth.has(x.p))))

function resetPasswordForm() {
  passwordForm.current = ''
  passwordForm.next = ''
  passwordForm.confirmation = ''
  passwordError.value = ''
}

function clearSession() {
  passwordDialog.value = false
  resetPasswordForm()
  auth.logout()
  router.push('/login')
}

async function logout(){
  try { await api('/auth/logout',{method:'POST'}); clearSession() }
  catch(e) { if(sessionStorage.getItem('hub-token')) ElMessage.error((e as Error).message) }
}

function accountCommand(command: unknown) {
  if (command === 'password' && !changingPassword.value) passwordDialog.value = true
  if (command === 'logout') void logout()
}

async function changePassword() {
  if (changingPassword.value) return
  passwordError.value = ''
  const { current, next, confirmation } = passwordForm
  if (!current) {
    passwordError.value = '请输入当前密码'
    return
  }
  const length = [...next].length
  if (length < 4 || length > 128) {
    passwordError.value = '新密码须为 4 至 128 个字符'
    return
  }
  if (next !== confirmation) {
    passwordError.value = '两次输入的新密码不一致'
    return
  }

  changingPassword.value = true
  try {
    const result = await api<{ password_changed: boolean }>('/auth/password', {
      method: 'POST',
      body: JSON.stringify({ current_password: current, new_password: next }),
    })
    if (!passwordDialog.value) return
    if (result?.password_changed !== true) throw new Error('未收到密码修改确认')
    ElMessage.success('密码已修改，请重新登录')
    clearSession()
  } catch (error) {
    if (passwordDialog.value) {
      passwordError.value = error instanceof Error ? error.message : '密码修改失败，请稍后再试'
    }
  } finally {
    changingPassword.value = false
  }
}

window.addEventListener('hub-session-expired',clearSession)
</script>
<template>
  <router-view v-if="route.path==='/login'" />
  <div v-else class="workspace">
    <aside class="sidebar">
      <router-link class="brand" to="/access"><span class="brand-mark"><el-icon><Collection /></el-icon></span><span>Knowledge Hub<small>知识管理平台</small></span></router-link>
      <div class="nav-label">工作空间</div>
      <nav aria-label="主导航"><router-link v-for="link in links" :key="link.path" :to="link.path"><el-icon><component :is="link.icon" /></el-icon>{{link.label}}</router-link></nav>
      <div class="sidebar-bottom"><div class="environment">知识管理工作空间</div><p>让知识有序流动<br>让每次访问有据可查</p></div>
    </aside>
    <div class="main-shell">
      <header class="topbar">
        <span class="breadcrumb">工作空间 <span>/</span> <strong>{{route.meta.title}}</strong></span>
        <el-dropdown trigger="click" placement="bottom-end" size="large" @command="accountCommand">
          <button type="button" class="user-menu" :aria-label="`${auth.user?.display_name ?? ''} 账号菜单`">
            <span class="avatar" aria-hidden="true">{{auth.user?.display_name.slice(0,1)}}</span>
            <span><strong>{{auth.user?.display_name}}</strong><small>{{auth.user?.role_names.join(' · ')}}</small></span>
            <el-icon aria-hidden="true"><ArrowDown /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="password">修改密码</el-dropdown-item>
              <el-dropdown-item command="logout">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </header>
      <main><router-view /></main>
      <footer>Knowledge Hub <span>知识访问始终由当前身份与授权决定</span></footer>
    </div>
    <el-dialog
      v-model="passwordDialog" title="修改密码" width="min(440px, calc(100% - 32px))"
      :close-on-click-modal="!changingPassword" :close-on-press-escape="!changingPassword"
      :show-close="!changingPassword" @close="resetPasswordForm"
    >
      <el-form id="change-password-form" label-position="top" :disabled="changingPassword" @submit.prevent="changePassword">
        <el-form-item label="当前密码">
          <el-input v-model="passwordForm.current" type="password" autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="passwordForm.next" type="password" autocomplete="new-password" placeholder="4 至 128 个字符" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input v-model="passwordForm.confirmation" type="password" autocomplete="new-password" />
        </el-form-item>
        <el-alert v-if="passwordError" :title="passwordError" type="error" :closable="false" show-icon />
      </el-form>
      <template #footer>
        <el-button :disabled="changingPassword" @click="passwordDialog = false">取消</el-button>
        <el-button type="primary" native-type="submit" form="change-password-form" :loading="changingPassword">确认修改</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.user-menu {
  border: 0;
  background: transparent;
  color: inherit;
  padding: 0;
  text-align: left;
  cursor: pointer;
  border-radius: 8px;
}
.user-menu:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 4px;
}
</style>
