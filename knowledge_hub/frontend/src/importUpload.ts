const maxImportFiles = 20
const maxImportAttachments = 200
const mebibyte = 1024 * 1024
const maxFileBytes = 20 * mebibyte
const maxAttachmentBytes = 100 * mebibyte
const documentSuffixes = ['.pdf', '.docx', '.md', '.txt']
const imageSuffixes = ['.png', '.jpg', '.jpeg', '.gif', '.webp']

export interface ImportFile {
  file: File
  path: string
  error: string
  kind: 'document' | 'image' | 'other'
}

interface ImportPosition {
  file_index?: number
  relative_path?: string
}

export interface ImportResult {
  items: (ImportPosition & { document_id: string; revision_id: string; job_id: string })[]
  errors: (ImportPosition & { filename: string; status: number; message: string })[]
}

export function importFileLabel(position: ImportPosition, fallback: string) {
  const path = position.relative_path || fallback
  const index = position.file_index
  return index !== undefined && Number.isInteger(index) && index >= 0
    ? `第 ${index + 1} 项 · ${path}`
    : path
}

export function failedImportDocuments(result: ImportResult, documents: ImportFile[]) {
  const positions = [...result.items, ...result.errors]
  if (positions.length !== documents.length) return []
  const located = new Set<number>()
  for (const { file_index: index, relative_path: path } of positions) {
    if (index === undefined || !Number.isInteger(index) || !path || documents[index]?.path !== path || located.has(index)) return []
    located.add(index)
  }
  const failed = new Set(result.errors.map(error => error.file_index))
  return documents.filter((_, index) => failed.has(index))
}

export function importFile(file: File, path = file.webkitRelativePath || file.name): ImportFile {
  const suffix = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() ?? ''
  const kind = documentSuffixes.includes(suffix) ? 'document' : imageSuffixes.includes(suffix) ? 'image' : 'other'
  let error = ''
  if (suffix === '.doc') error = '请转换为 DOCX 后上传'
  else if (kind === 'other') error = '不支持的文档或图片格式'
  else if (file.size === 0 || file.size > maxFileBytes) {
    error = kind === 'image' ? '附件图片须为 1 字节至 20 MiB' : '单篇文档须为 1 字节至 20 MiB'
  }
  return { file, path: path.replaceAll('\\', '/'), kind, error }
}

export function prepareImport(entries: ImportFile[]) {
  const documents = entries.filter(entry => entry.kind === 'document' && !entry.error)
  const imagePrefixes = documents
    .filter(entry => entry.file.name.toLowerCase().endsWith('.md'))
    .map(entry => entry.path.slice(0, entry.path.lastIndexOf('/') + 1) + 'images/')
  const attachments: ImportFile[] = []
  const excluded: (ImportFile & { source: ImportFile })[] = []
  const paths = new Set<string>()
  let invalidAttachment = false

  for (const entry of entries) {
    if (entry.kind !== 'image') {
      if (entry.error) excluded.push({ ...entry, source: entry })
      continue
    }
    if (!imagePrefixes.some(prefix => entry.path.startsWith(prefix))) {
      excluded.push({ ...entry, source: entry, error: '图片须位于同批 Markdown 的同级 images 目录中' })
      continue
    }
    if (entry.error || paths.has(entry.path)) {
      excluded.push({ ...entry, source: entry, error: entry.error || '图片相对路径重复' })
      invalidAttachment = true
      continue
    }
    paths.add(entry.path)
    attachments.push(entry)
  }

  let blocker = ''
  if (documents.length > maxImportFiles) blocker = '本批超过 20 篇文档，请缩小选择范围后重选。'
  else if (attachments.length > maxImportAttachments) blocker = '本批超过 200 张配套图片，请拆分后重选。'
  else if (attachments.reduce((total, entry) => total + entry.file.size, 0) > maxAttachmentBytes) {
    blocker = '本批配套图片合计超过 100 MiB，请拆分后重选。'
  } else if (invalidAttachment) {
    blocker = '请修正下方无效的配套图片后重新选择。'
  }
  return { documents, attachments, excluded, blocker }
}

export async function droppedFiles(data: DataTransfer): Promise<ImportFile[]> {
  // 浏览器只在 drop 事件期间允许读取 DataTransferItem。
  const items = Array.from(data.items)
    .filter(item => item.kind === 'file')
    .map(item => ({ entry: item.webkitGetAsEntry?.(), file: item.getAsFile() }))
  const files = Array.from(data.files)
  if (!items.length) return files.map(file => importFile(file))
  const result: ImportFile[] = []

  async function readEntry(entry: FileSystemEntry): Promise<void> {
    if (entry.isFile) {
      const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject))
      result.push(importFile(file, entry.fullPath.replace(/^\//, '')))
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader()
      while (true) {
        const entries = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject))
        if (!entries.length) return
        for (const child of entries) await readEntry(child)
      }
    }
  }

  for (const item of items) {
    if (item.entry) await readEntry(item.entry)
    else if (item.file) result.push(importFile(item.file))
  }
  return result
}

export function submitImport(
  form: FormData,
  signal: AbortSignal,
  onProgress: (progress: number | null) => void,
): Promise<ImportResult> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    const abort = () => request.abort()
    const uncertain = () => reject(new Error('未收到受理确认'))
    request.open('POST', '/api/v1/imports')
    request.responseType = 'json'
    const token = sessionStorage.getItem('hub-token')
    if (token) request.setRequestHeader('Authorization', `Bearer ${token}`)
    request.upload.onprogress = event => onProgress(event.lengthComputable && event.total
      ? Math.floor(event.loaded * 100 / event.total)
      : null)
    request.upload.onload = () => onProgress(100)
    request.onload = () => {
      const body = request.response
      if (request.status === 401) {
        sessionStorage.removeItem('hub-token')
        window.dispatchEvent(new Event('hub-session-expired'))
      }
      if (request.status >= 200 && request.status < 300 && Array.isArray(body?.items) && Array.isArray(body?.errors)) {
        resolve(body)
      } else if (request.status >= 400 && request.status < 500 && body?.message) {
        reject(new ImportRejected(body.message))
      } else {
        uncertain()
      }
    }
    request.onerror = uncertain
    request.onabort = uncertain
    request.ontimeout = uncertain
    request.onloadend = () => signal.removeEventListener('abort', abort)
    signal.addEventListener('abort', abort, { once: true })
    request.send(form)
  })
}

export class ImportRejected extends Error {}
