import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({plugins:[vue()],server:{proxy:{'/api':'http://127.0.0.1:18500','/health':'http://127.0.0.1:18500'}},build:{chunkSizeWarningLimit:1200}})
