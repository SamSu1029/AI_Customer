<script setup lang="ts">
import { computed, defineComponent, h } from 'vue'
import { ElMessage } from 'element-plus'
import { codeTokens, inlineMarkdown, markdownBlocks } from '../chatMarkdown'

const props = defineProps<{ text: string }>()
const blocks = computed(() => markdownBlocks(props.text))
const RenderInline = defineComponent({
  props: { text: { type: String, required: true } },
  setup(props) {
    return () => inlineMarkdown(props.text).map(part => part.tag ? h(part.tag, part.text) : part.text)
  },
})

async function copyCode(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('代码已复制')
  } catch {
    ElMessage.error('无法访问剪贴板，可选择代码后复制')
  }
}
</script>

<template>
  <div class="chat-markdown">
    <template v-for="(block, index) in blocks" :key="index">
      <component :is="'h'+block.level" v-if="block.kind==='heading'"><RenderInline :text="block.text" /></component>
      <p v-else-if="block.kind==='paragraph'"><RenderInline :text="block.text" /></p>
      <blockquote v-else-if="block.kind==='quote'"><RenderInline :text="block.text" /></blockquote>
      <hr v-else-if="block.kind==='rule'" />
      <component :is="block.ordered?'ol':'ul'" v-else-if="block.kind==='list'">
        <li v-for="(item,i) in block.items" :key="i"><RenderInline :text="item" /></li>
      </component>
      <div v-else-if="block.kind==='table'" class="markdown-table">
        <table>
          <thead><tr><th v-for="(header,column) in block.headers" :key="column" scope="col"><RenderInline :text="header" /></th></tr></thead>
          <tbody><tr v-for="(row,i) in block.rows" :key="i">
            <td v-for="(_,column) in block.headers" :key="column"><RenderInline :text="row[column] ?? ''" /></td>
          </tr></tbody>
        </table>
      </div>
      <div v-else-if="block.kind==='code'" class="code-block">
        <div class="code-actions"><span>{{ block.language || '代码' }}</span><button type="button" @click="copyCode(block.text)">复制代码</button></div>
        <pre><code><span v-for="(part,i) in codeTokens(block.text)" :key="i" :class="part.kind">{{ part.text }}</span></code></pre>
      </div>
    </template>
  </div>
</template>

<style scoped>
.chat-markdown{line-height:1.7;overflow-wrap:anywhere}
.chat-markdown :where(p,blockquote,ul,ol,h3,h4,h5,h6){margin:0 0 10px}
.chat-markdown :where(p,blockquote){white-space:pre-line}
.chat-markdown :deep(:not(pre)>code){padding:2px 5px;border-radius:4px;background:#e9eff9;font-size:.92em}
.chat-markdown blockquote{border-left:3px solid #95acd2;padding-left:12px;color:#506481}
.chat-markdown ul,.chat-markdown ol{padding-left:24px}
.chat-markdown hr{border:0;border-top:1px solid #e3eaf4;margin:12px 0}
.markdown-table{overflow:auto;margin-bottom:10px}
.markdown-table table{border-collapse:collapse;font-size:.92em}
.markdown-table th,.markdown-table td{text-align:left;border:1px solid #dfe7f3;padding:6px 10px}
.markdown-table th{background:#e9eff9}
.code-block{background:#182a44;color:#e7eef9;border-radius:9px;margin:10px 0;min-width:0}
.code-actions{display:flex;justify-content:space-between;align-items:center;gap:10px;border-bottom:1px solid #415473;padding:7px 12px;font-size:14px;color:#c4d3ed}
.code-actions button{background:transparent;border:1px solid #8296b7;color:#e7eef9;border-radius:4px;padding:3px 7px;cursor:pointer}
.code-block pre{margin:0;padding:12px;overflow:auto;line-height:1.6}
.code-block pre code{white-space:pre}
.code-block .keyword{color:#dcb4ff}.code-block .string{color:#a7e4be}.code-block .number{color:#ffd98f}.code-block .comment{color:#a3b3c7}
</style>
