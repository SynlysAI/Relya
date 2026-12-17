import { defineConfig } from 'vite';

const target = process.env.RELYA_API_TARGET ?? 'http://127.0.0.1:8000';

export default defineConfig({
  // 固定端口，便于把浏览器源地址稳定地加入后端的 DJANGO_CSRF_TRUSTED_ORIGINS。
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': target, '/admin': target, '/static': target } },
  preview: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': target, '/admin': target, '/static': target } },
});
