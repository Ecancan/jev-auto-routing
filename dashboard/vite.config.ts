/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
// Build output lands directly in the Python package so the published wheel
// stays stdlib-only: no Node is required at install or run time.
export default defineConfig({
  plugins: [react()],
  base: '/dashboard/',
  build: {
    outDir: '../src/jev_router/data/dashboard',
    emptyOutDir: true,
    assetsDir: 'assets',
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    coverage: {
      provider: 'v8',
      reporter: ['text', 'html'],
    },
  },
})
