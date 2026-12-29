import process from 'node:process'
import { defineConfig, devices } from '@playwright/test'

/**
 * P1-03 个人随笔隔离试用验收专用配置。
 * - 不启动 mock 前端 webServer，直接连 scripts/start-trial.sh 启动的隔离栈；
 * - 关闭 screenshot/video 自动归档，避免任何笔记截图残留到仓库目录；
 * - 默认不会被 playwright.config.ts（testDir ./e2e 但 spec 内要求 PN_TRIAL_LIVE=1）执行。
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: 'personal-notes-b2-live.spec.ts',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  outputDir: process.env.PN_TRIAL_PW_OUTPUT || '../.local/trial/pw-output',
  use: {
    baseURL: process.env.PN_TRIAL_FRONTEND_URL || 'http://127.0.0.1:5210',
    actionTimeout: 15_000,
    headless: true,
    screenshot: 'off',
    video: 'off',
    trace: 'off',
  },
  projects: [
    {
      name: 'chromium-live',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
})
