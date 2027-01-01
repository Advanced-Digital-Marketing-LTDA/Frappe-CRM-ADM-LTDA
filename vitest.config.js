import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    dir: 'tests/js',
    environment: 'jsdom',
    reporters: ['default', 'junit'],
    outputFile: { junit: 'reports/js.xml' },
  },
})
