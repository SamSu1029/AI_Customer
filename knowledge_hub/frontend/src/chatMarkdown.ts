type TextBlock = { kind: 'paragraph' | 'quote'; text: string }
type Block = TextBlock | { kind: 'heading'; level: number; text: string }
  | { kind: 'code'; language: string; text: string }
  | { kind: 'list'; ordered: boolean; items: string[] }
  | { kind: 'table'; headers: string[]; rows: string[][] }
  | { kind: 'rule' }

const fence = /^ {0,3}(\x60{3,}|~{3,}) *([\w+#.-]*)\s*$/
const heading = /^ {0,3}(#{1,6})[ \t]+(.+)$/
const listItem = /^ {0,3}([-+*]|\d+[.)])[ \t]+(.+)$/
const rule = /^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/
const tableDivider = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/

function cells(line: string) {
  return line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim())
}

export function markdownBlocks(input: string): Block[] {
  const lines = input.replace(/\r\n?/g, '\n').split('\n')
  const blocks: Block[] = []
  let index = 0
  while (index < lines.length) {
    const line = lines[index]
    if (!line.trim()) { index++; continue }
    const code = line.match(fence)
    if (code) {
      const body: string[] = []
      const closing = new RegExp('^ {0,3}' + code[1][0] + '{' + code[1].length + ',}\\s*$')
      index++
      while (index < lines.length && !closing.test(lines[index])) body.push(lines[index++])
      if (index < lines.length) index++
      blocks.push({ kind: 'code', language: code[2], text: body.join('\n') })
      continue
    }
    const title = line.match(heading)
    if (title) {
      blocks.push({ kind: 'heading', level: Math.min(title[1].length + 2, 6), text: title[2] })
      index++
      continue
    }
    if (rule.test(line)) {
      blocks.push({ kind: 'rule' })
      index++
      continue
    }
    if (line.includes('|') && tableDivider.test(lines[index + 1] ?? '')) {
      const headers = cells(line)
      const rows: string[][] = []
      index += 2
      while (index < lines.length && lines[index].includes('|') && !fence.test(lines[index])) rows.push(cells(lines[index++]))
      blocks.push({ kind: 'table', headers, rows })
      continue
    }
    if (line.startsWith('>')) {
      const quote: string[] = []
      while (index < lines.length && lines[index].startsWith('>')) quote.push(lines[index++].replace(/^> ?/, ''))
      blocks.push({ kind: 'quote', text: quote.join('\n') })
      continue
    }
    const item = line.match(listItem)
    if (item) {
      const ordered = /^\d/.test(item[1])
      const items: string[] = []
      while (index < lines.length) {
        const next = lines[index].match(listItem)
        if (!next || /^\d/.test(next[1]) !== ordered) break
        items.push(next[2])
        index++
      }
      blocks.push({ kind: 'list', ordered, items })
      continue
    }
    const paragraph = [line]
    index++
    while (index < lines.length && lines[index].trim() && !fence.test(lines[index]) && !heading.test(lines[index])
      && !rule.test(lines[index]) && !listItem.test(lines[index]) && !lines[index].startsWith('>')
      && !(lines[index].includes('|') && tableDivider.test(lines[index + 1] ?? ''))) paragraph.push(lines[index++])
    blocks.push({ kind: 'paragraph', text: paragraph.join('\n') })
  }
  return blocks
}

export function inlineMarkdown(text: string) {
  const pattern = /\x60([^\x60\n]+)\x60|\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*|~~([^~\n]+)~~/g
  const parts: { tag?: 'code' | 'strong' | 'em' | 's'; text: string }[] = []
  let offset = 0
  for (const match of text.matchAll(pattern)) {
    if (match.index > offset) parts.push({ text: text.slice(offset, match.index) })
    const tag = match[1] ? 'code' : match[2] || match[3] ? 'strong' : match[4] ? 'em' : 's'
    parts.push({ tag, text: match[1] ?? match[2] ?? match[3] ?? match[4] ?? match[5] })
    offset = match.index + match[0].length
  }
  if (offset < text.length) parts.push({ text: text.slice(offset) })
  return parts
}

export function codeTokens(text: string) {
  const pattern = /(?<comment>\/\/[^\n]*|\/\*[\s\S]*?\*\/|#[^\n]*)|(?<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(?<number>\b\d+(?:\.\d+)?\b)|(?<keyword>\b(?:const|let|var|async|await|function|return|if|else|for|while|class|new|import|export|from|def|print|elif|except|try|raise|with|pass|yield|null|None|true|false|True|False|SELECT|FROM|WHERE|JOIN|ORDER BY|INSERT|UPDATE|DELETE|AND|OR|AS)\b)/g
  const parts: { kind: string; text: string }[] = []
  let offset = 0
  for (const match of text.matchAll(pattern)) {
    if (match.index > offset) parts.push({ kind: '', text: text.slice(offset, match.index) })
    const kind = Object.keys(match.groups ?? {}).find(key => match.groups?.[key]) ?? ''
    parts.push({ kind, text: match[0] })
    offset = match.index + match[0].length
  }
  if (offset < text.length) parts.push({ kind: '', text: text.slice(offset) })
  return parts
}
