import { createRouter, createWebHistory } from 'vue-router'
import { useAuth } from './stores/auth'
import Login from './views/Login.vue'
import Access from './views/Access.vue'
import Organization from './views/Organization.vue'
import Knowledge from './views/Knowledge.vue'
import Query from './views/Query.vue'
import Operations from './views/Operations.vue'
import Audit from './views/Audit.vue'
import ModelConfigs from './views/ModelConfigs.vue'

export const router = createRouter({history:createWebHistory(),routes:[
  {path:'/login',component:Login,meta:{title:'登录'}},
  {path:'/',redirect:'/access'},
  {path:'/access',component:Access,meta:{title:'我的访问权限'}},
  {path:'/settings/organization',component:Organization,meta:{title:'组织与权限',permission:'admin.organization'}},
  {path:'/knowledge',component:Knowledge,meta:{title:'知识中心'}},
  {path:'/chat',component:Query,meta:{title:'智能问答',permission:'chat.ask'}},
  {path:'/operations',component:Operations,meta:{title:'知识运营',permissions:['faq.review','ops.review']}},
  {path:'/dashboard',component:()=>import('./views/Dashboard.vue'),meta:{title:'运营看板',permission:'dashboard.view'}},
  {path:'/audit',component:Audit,meta:{title:'运营审计',systemAdmin:true}},
  {path:'/settings/models',component:ModelConfigs,meta:{title:'模型配置',systemAdmin:true}},
  {path:'/:pathMatch(.*)*',redirect:'/access'},
]})
router.beforeEach(async to => {
  // 导航守卫只改善体验；后端仍对每个受保护操作读取当前身份并鉴权。
  if (to.path === '/login') return true
  const auth = useAuth()
  if (!sessionStorage.getItem('hub-token')) return '/login'
  try { await auth.refresh() } catch { auth.logout(); return '/login' }
  if (to.meta.permission && !auth.has(String(to.meta.permission))) return '/access'
  if (Array.isArray(to.meta.permissions) && !to.meta.permissions.some(permission => auth.has(String(permission)))) return '/access'
  if (to.meta.systemAdmin && !auth.isSystemAdmin) return '/access'
})
