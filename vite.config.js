import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // npm run server: deploy/dashboard_server.py on its default port.
  server: { proxy: { '/api': 'http://localhost:8080' } },
})
