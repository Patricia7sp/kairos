const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  timeout: 300000,
  use: { trace: 'retain-on-failure', screenshot: 'only-on-failure' },
  projects: [390, 900, 1400].map(width => ({
    name: `${width}px`, use: { viewport: { width, height: 900 } },
  })),
});
