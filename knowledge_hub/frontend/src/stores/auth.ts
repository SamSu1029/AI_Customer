import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '../api'

export type User = {id:string; username:string; display_name:string; department_id:string; role_ids:string[]; role_names:string[]; permissions:string[]; security_epoch:number}
export const useAuth = defineStore('auth', () => {
  const user = ref<User | null>(null)
  async function refresh() { user.value = await api<User>('/auth/me') }
  async function login(username:string, password:string) {
    const result = await api('/auth/login',{method:'POST',body:JSON.stringify({username,password})})
    sessionStorage.setItem('hub-token',result.access_token)
    await refresh()
  }
  function logout() { sessionStorage.removeItem('hub-token'); user.value = null }
  const has = (permission:string) => Boolean(user.value?.permissions.includes(permission))
  const isSystemAdmin = computed(() => Boolean(user.value?.role_ids.includes('role-admin')))
  return {user,refresh,login,logout,has,isSystemAdmin}
})
