import { defineConfig } from 'vite';

const target = process.env.RELYA_API_TARGET ?? 'http://127.0.0.1:8000';

export default defineConfig({
  server: { proxy: { '/api': target, '/admin': target, '/static': target } },
  preview: { proxy: { '/api': target, '/admin': target, '/static': target } },
});
