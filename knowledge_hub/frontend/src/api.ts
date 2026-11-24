export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
  }
}

export function expireSession() {
  sessionStorage.removeItem('hub-token')
  window.dispatchEvent(new Event('hub-session-expired'))
}

export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const token = sessionStorage.getItem('hub-token')
  const response = await fetch('/api/v1' + path, {
    ...options,
    headers: {...(options.body instanceof FormData ? {} : {'Content-Type':'application/json'}), ...(token ? {Authorization:`Bearer ${token}`} : {}), ...options.headers},
  })
  if (!response.ok) {
    if (response.status === 401 && path !== '/auth/login') expireSession()
    const data = await response.json().catch(() => null)
    throw new ApiError(response.status, typeof data?.message === 'string' ? data.message : '请求失败，请稍后再试')
  }
  return response.json()
}
