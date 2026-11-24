<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '../api'
import { queryImage } from '../queryApi'
import type { QueryImage } from '../queryApi'

type Preview = QueryImage & { blobUrl?: string; unavailable?: boolean }
const props = defineProps<{ images: QueryImage[]; label: string }>()
const emit = defineEmits<{ 'access-denied': [status: number] }>()
const previews = ref<Preview[]>([])
const original = ref<Preview>()
let request: AbortController | undefined

function release() {
  request?.abort()
  original.value = undefined
  for (const item of previews.value) {
    if (item.blobUrl) URL.revokeObjectURL(item.blobUrl)
  }
  previews.value = []
}

function badImage(item: Preview) {
  if (item.blobUrl) URL.revokeObjectURL(item.blobUrl)
  item.blobUrl = undefined
  item.unavailable = true
  if (original.value === item) original.value = undefined
}

watch(() => props.images, images => {
  release()
  const controller = new AbortController()
  request = controller
  previews.value = Array.from(new Map(images.map(image => [image.url, { ...image }])).values())
  for (const item of previews.value) {
    void queryImage(item, controller.signal).then(blob => {
      if (!controller.signal.aborted) item.blobUrl = URL.createObjectURL(blob)
    }).catch(error => {
      if (controller.signal.aborted) return
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        release()
        emit('access-denied', error.status)
      } else {
        badImage(item)
        if (error instanceof ApiError && error.status === 404) emit('access-denied', 404)
      }
    })
  }
}, { immediate: true })

onBeforeUnmount(release)
</script>

<template>
  <section class="query-images" :aria-label="label">
    <h3>{{label}}</h3>
    <ul>
      <li v-for="item in previews" :key="item.url">
        <button v-if="item.blobUrl" type="button" class="query-image-button" :aria-label="'查看原图：'+item.name"
          @click="original=item">
          <img :src="item.blobUrl" :alt="item.description||item.name" @error="badImage(item)" />
          <span>{{item.name}}</span>
        </button>
        <p v-else class="muted query-image-status">{{item.unavailable?'图片暂不可预览':'正在读取关联图片…'}}</p>
      </li>
    </ul>
    <el-dialog :model-value="!!original" title="关联图片原图" width="min(940px, 94vw)" append-to-body @close="original=undefined">
      <figure v-if="original?.blobUrl" class="query-original">
        <img :src="original.blobUrl" :alt="original.description||original.name" @error="original&&badImage(original)" />
        <figcaption>{{original.description||original.name}}</figcaption>
      </figure>
    </el-dialog>
  </section>
</template>

<style scoped>
.query-images{margin-top:10px}.query-images h3{font-size:16px;margin-bottom:6px}
.query-images ul{display:flex;flex-wrap:wrap;gap:8px;padding:0;margin:0;list-style:none}
.query-image-button{display:grid;gap:4px;justify-items:start;width:172px;max-width:100%;padding:6px;background:white;color:#24559c;border:1px solid #dbe5f4;border-radius:7px;cursor:pointer}
.query-image-button img{width:100%;height:96px;object-fit:contain;border-radius:4px;background:#f4f7fb}
.query-image-button span{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px}
.query-image-status{margin:3px 0}.query-original{margin:0;text-align:center}
.query-original img{max-width:100%;max-height:70vh;object-fit:contain}
.query-original figcaption{margin-top:8px;overflow-wrap:anywhere}
</style>
