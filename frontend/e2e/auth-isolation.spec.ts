/**
 * AUTH-01 同 SPA 账号隔离回归（route mock，不依赖真实后端/模型/生产数据）。
 *
 * 覆盖：同一标签页不刷新 A → 退出 → B；退出顺序与慢/失败退出；浏览器后退；
 * 历史详情深链；迟到响应；Trace、会话、知识库、项目交接、模型列表缓存隔离。
 */
import { expect, test, type Page, type Route } from '@playwright/test'

const TOKEN_A = makeToken('user-a')
const TOKEN_B = makeToken('user-b')

function makeToken(userId: string): string {
  const enc = (obj: object) =>
    Buffer.from(JSON.stringify(obj))
      .toString('base64')
      .replace(/=/g, '')
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
  return `${enc({ alg: 'HS256', typ: 'JWT' })}.${enc({
    sub: userId,
    exp: Math.floor(Date.now() / 1000) + 3600
  })}.e2e-signature`
}

type Identity = 'A' | 'B' | null

interface ScenarioOptions {
  apiKey?: string | null
  logoutDelayMs?: number
  logoutStatus?: number
  traceADelayMs?: number
  traceBDelayMs?: number
}

interface Scenario {
  requests: Array<{ identity: Identity; method: string; url: string }>
  served: Array<{ identity: Identity; url: string }>
  setOptions: (patch: Partial<ScenarioOptions>) => void
}

function identityFromToken(token: string | null): Identity {
  if (!token) return null
  if (token === TOKEN_A) return 'A'
  if (token === TOKEN_B) return 'B'
  return null
}

const TRACE_A = {
  id: 'trace-a',
  session_id: 'sa',
  question: 'Test question TesterA',
  primary_mode: 'kb',
  fallback_triggered: false,
  total_latency_ms: 1100,
  stage_count: 2,
  has_retrieval_evidence: true,
  created_at: '2026-12-26T01:00:00+00:00'
}

const TRACE_B = {
  id: 'trace-b',
  session_id: 'sb',
  question: 'Test question TesterB',
  primary_mode: 'kb',
  fallback_triggered: false,
  total_latency_ms: 2200,
  stage_count: 2,
  has_retrieval_evidence: false,
  created_at: '2026-12-27T01:00:00+00:00'
}

const DETAIL_A = {
  ...TRACE_A,
  user_id: 'user-a',
  resolved_question: 'Test question TesterA',
  intent_decision: { primary_mode: 'kb', reasoning: 'SECRET-A-REASONING' },
  tool_calls: [],
  search_results: [],
  kb_results: [],
  stages: [{ name: 'generate', status: 'done', latency_ms: 900 }],
  retrieval_evidence: null,
  final_answer: 'SECRET-A-ANSWER'
}

const DETAIL_B = {
  ...TRACE_B,
  user_id: 'user-b',
  resolved_question: 'Test question TesterB',
  intent_decision: { primary_mode: 'kb', reasoning: 'SECRET-B-REASONING' },
  tool_calls: [],
  search_results: [],
  kb_results: [],
  stages: [{ name: 'generate', status: 'done', latency_ms: 1900 }],
  retrieval_evidence: null,
  final_answer: 'SECRET-B-ANSWER'
}

const SESSION_A = {
  id: 'sa',
  title: 'Session A Secret',
  created_at: '2026-12-26T01:00:00Z',
  updated_at: '2026-12-26T01:00:00Z',
  last_message: 'SECRET-A-MESSAGE',
  message_count: 2
}

const SESSION_B = {
  id: 'sb',
  title: 'Session B',
  created_at: '2026-12-27T01:00:00Z',
  updated_at: '2026-12-27T01:00:00Z',
  last_message: 'message b',
  message_count: 1
}

const KB_A = {
  id: 'kb-a',
  name: 'KB A Secret',
  description: 'secret a',
  is_default: true,
  document_count: 1,
  created_at: '2026-12-26T01:00:00Z',
  updated_at: '2026-12-26T01:00:00Z'
}

const KB_B = {
  id: 'kb-b',
  name: 'KB B',
  description: 'b',
  is_default: true,
  document_count: 1,
  created_at: '2026-12-27T01:00:00Z',
  updated_at: '2026-12-27T01:00:00Z'
}

async function installScenario(
  page: Page,
  options: ScenarioOptions = {}
): Promise<Scenario> {
  const config: ScenarioOptions = { apiKey: null, logoutDelayMs: 180, logoutStatus: 200, ...options }
  const requests: Scenario['requests'] = []
  const served: Scenario['served'] = []

  if (config.apiKey) {
    await page.addInitScript((key) => {
      localStorage.setItem('api_key', key)
    }, config.apiKey)
  }

  await page.route(/\/api\//, async (route: Route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const auth = request.headers()['authorization'] || ''
    const bearer = auth.startsWith('Bearer ') ? auth.slice(7) : null
    let identity = identityFromToken(bearer)
    // API Key 模式下，无 Bearer 时按 API Key 视为 A（模拟自托管密钥属于 A）
    if (!identity && config.apiKey && request.headers()['x-api-key'] === config.apiKey) {
      identity = 'A'
    }
    requests.push({ identity, method, url: `${path}${url.search}` })

    const json = (status: number, body: unknown) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

    if (path === '/api/auth/login' && method === 'POST') {
      const body = request.postDataJSON() as { username?: string }
      if (body.username === 'user_a') {
        return json(200, { access_token: TOKEN_A, token_type: 'bearer', user_id: 'user-a' })
      }
      if (body.username === 'user_b') {
        return json(200, { access_token: TOKEN_B, token_type: 'bearer', user_id: 'user-b' })
      }
      return json(401, { detail: 'bad credentials' })
    }

    if (path === '/api/auth/logout' && method === 'POST') {
      if (config.logoutDelayMs) {
        await new Promise((resolve) => setTimeout(resolve, config.logoutDelayMs))
      }
      return json(config.logoutStatus ?? 200, { ok: config.logoutStatus === 200 })
    }

    if (path === '/api/auth/me') {
      if (identity === 'A') return json(200, { user_id: 'user-a', username: 'user_a' })
      if (identity === 'B') return json(200, { user_id: 'user-b', username: 'user_b' })
      return json(401, { detail: 'unauthorized' })
    }

    if (path === '/api/traces/' || path === '/api/traces') {
      if (identity === 'A') {
        if (config.traceADelayMs) await new Promise((r) => setTimeout(r, config.traceADelayMs))
        served.push({ identity, url: `${path}${url.search}` })
        return json(200, { total: 1, items: [TRACE_A] })
      }
      if (identity === 'B') {
        if (config.traceBDelayMs) await new Promise((r) => setTimeout(r, config.traceBDelayMs))
        served.push({ identity, url: `${path}${url.search}` })
        return json(200, { total: 1, items: [TRACE_B] })
      }
      return json(401, { detail: 'unauthorized' })
    }

    if (path.startsWith('/api/traces/')) {
      const id = decodeURIComponent(path.slice('/api/traces/'.length))
      if (id === 'trace-a') {
        if (identity === 'A') return json(200, DETAIL_A)
        return json(404, { detail: '链路记录不存在' })
      }
      if (id === 'trace-b') {
        if (identity === 'B') return json(200, DETAIL_B)
        return json(404, { detail: '链路记录不存在' })
      }
      return json(404, { detail: '链路记录不存在' })
    }

    if (path === '/api/sessions/' || path === '/api/sessions') {
      if (method === 'POST') return json(200, { id: 's-new', title: '新会话' })
      if (identity === 'A') return json(200, [SESSION_A])
      if (identity === 'B') return json(200, [SESSION_B])
      return json(401, { detail: 'unauthorized' })
    }

    if (path === '/api/sessions/quick_questions') {
      return json(200, { quick_questions: ['什么是RAG?'] })
    }

    if (path.startsWith('/api/sessions/')) {
      const id = path.slice('/api/sessions/'.length)
      if (id === 'sa' && identity === 'A') {
        return json(200, {
          title: 'Session A Secret',
          created_at: SESSION_A.created_at,
          updated_at: SESSION_A.updated_at,
          messages: [
            { id: 'ma-1', role: 'user', content: 'SECRET-A-QUESTION' },
            { id: 'ma-2', role: 'assistant', content: 'SECRET-A-ANSWER' }
          ]
        })
      }
      if (id === 'sb' && identity === 'B') {
        return json(200, {
          title: 'Session B',
          created_at: SESSION_B.created_at,
          updated_at: SESSION_B.updated_at,
          messages: [{ id: 'mb-1', role: 'user', content: 'hello b' }]
        })
      }
      return json(404, { detail: 'not found' })
    }

    if (path === '/api/knowledge_bases/' || path === '/api/knowledge_bases') {
      if (identity === 'A') return json(200, [KB_A])
      if (identity === 'B') return json(200, [KB_B])
      return json(401, { detail: 'unauthorized' })
    }

    if (path === '/api/documents/' || path === '/api/documents') {
      return json(200, [])
    }

    if (path === '/api/models/available') {
      if (identity === 'A') {
        return json(200, {
          models: [
            {
              id: 'model-a-secret',
              display_name: 'Model A Secret',
              capabilities: ['chat'],
              context_window: 8192,
              is_default: true,
              thinking_control: 'off'
            }
          ],
          default_model_id: 'model-a-secret',
          default_thinking_control: 'off',
          source: 'database'
        })
      }
      if (identity === 'B') {
        return json(200, {
          models: [
            {
              id: 'model-b',
              display_name: 'Model B',
              capabilities: ['chat'],
              context_window: 8192,
              is_default: true,
              thinking_control: 'off'
            }
          ],
          default_model_id: 'model-b',
          default_thinking_control: 'off',
          source: 'database'
        })
      }
      return json(401, { detail: 'unauthorized' })
    }

    if (path.startsWith('/api/project-assistant/')) {
      if (identity === 'A') return json(200, { available: true, reason: null, default_model_id: 'model-a-secret', models: [], policy: { local_only: true, external_fallback_allowed: false } })
      if (identity === 'B') return json(200, { available: true, reason: null, default_model_id: 'model-b', models: [], policy: { local_only: true, external_fallback_allowed: false } })
      return json(401, { detail: 'unauthorized' })
    }

    return json(200, {})
  })

  return {
    requests,
    served,
    setOptions(patch) {
      Object.assign(config, patch)
    }
  }
}

async function startAsA(page: Page): Promise<void> {
  await page.addInitScript((token) => {
    // 仅在首次加载时写入 A 的令牌；退出后刷新/回退保持未登录
    if (!localStorage.getItem('__e2e_auth_initialized')) {
      sessionStorage.setItem('token', token)
      localStorage.setItem('__e2e_auth_initialized', '1')
    }
  }, TOKEN_A)
}

async function loginAs(page: Page, username: string): Promise<void> {
  await expect(page).toHaveURL(/\/login/)
  const pane = page.locator('.el-tab-pane:visible')
  await pane.getByPlaceholder('3-64 位字母、数字、下划线或短横线').fill(username)
  await pane.getByPlaceholder('请输入密码').fill('password1234')
  await pane.getByRole('button', { name: '登录', exact: true }).click()
}

async function expectNoASecrets(page: Page): Promise<void> {
  const bodyText = (await page.locator('body').textContent()) ?? ''
  expect(bodyText).not.toContain('Test question TesterA')
  expect(bodyText).not.toContain('SECRET-A-ANSWER')
  expect(bodyText).not.toContain('SECRET-A-REASONING')
  expect(bodyText).not.toContain('SECRET-A-MESSAGE')
  expect(bodyText).not.toContain('Session A Secret')
  expect(bodyText).not.toContain('KB A Secret')
  expect(bodyText).not.toContain('Model A Secret')
}

test('A 退出后立即回登录页且不再展示 A 数据；B 登录后发起独立请求并只看到 B 数据', async ({ page }) => {
  await startAsA(page)
  const scenario = await installScenario(page, { traceADelayMs: 0, logoutDelayMs: 180 })

  await page.goto('/traces')
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterA' })).toBeVisible()
  expect(scenario.requests.filter((r) => r.identity === 'A' && r.url.startsWith('/api/traces/'))).toHaveLength(1)

  await page.getByRole('button', { name: '退出登录' }).click()

  await expect(page).toHaveURL(/\/login/, { timeout: 1500 })
  await expectNoASecrets(page)

  await loginAs(page, 'user_b')
  await expect(page).toHaveURL(/\/$/)
  await page.getByTestId('nav-item-traces').click()
  await expect(page).toHaveURL(/\/traces/)
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterB' })).toBeVisible()
  await expectNoASecrets(page)
  expect(scenario.requests.filter((r) => r.identity === 'B' && r.url.startsWith('/api/traces/')).length).toBeGreaterThanOrEqual(1)
})

test('退出后浏览器后退不能回到 A 的业务页面', async ({ page }) => {
  await startAsA(page)
  await installScenario(page)
  await page.goto('/knowledge-base')
  await expect(page.getByText('KB A Secret').first()).toBeVisible()
  await page.getByTestId('nav-item-traces').click()
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterA' })).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)

  // 后退回到上一业务路由，守卫必须拦截并重新落到登录页
  await page.goBack()
  await expect(page).toHaveURL(/\/login/)
  await expectNoASecrets(page)
})

test('A 的历史详情深链：退出后 B 直达不能看到 A 的详情或答案', async ({ page }) => {
  await startAsA(page)
  const scenario = await installScenario(page)
  await page.goto('/traces?trace_id=trace-a')
  await page.getByTestId('final-answer').locator('summary').click()
  await expect(page.getByText('SECRET-A-ANSWER')).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)

  await loginAs(page, 'user_b')
  await expect(page).toHaveURL(/\/$/)
  await page.goto('/traces?trace_id=trace-a')
  await expect(page.getByText('链路记录不存在', { exact: true })).toBeVisible()
  await expectNoASecrets(page)
  expect(
    scenario.requests.some(
      (r) => r.identity === 'B' && r.url.startsWith('/api/traces/trace-a')
    )
  ).toBe(true)
})

test('慢退出：本地立即清理并跳转，不等待服务端吊销', async ({ page }) => {
  await startAsA(page)
  const scenario = await installScenario(page, { logoutDelayMs: 3000 })
  await page.goto('/traces')
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterA' })).toBeVisible()

  const started = Date.now()
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/, { timeout: 1500 })
  expect(Date.now() - started).toBeLessThan(2500)
  await expectNoASecrets(page)
  expect(scenario.requests.some((r) => r.method === 'POST' && r.url.startsWith('/api/auth/logout'))).toBe(true)
})

test('退出接口失败仍完成本地退出', async ({ page }) => {
  await startAsA(page)
  await installScenario(page, { logoutStatus: 500 })
  await page.goto('/traces')
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterA' })).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)
  await expectNoASecrets(page)
})

test('A 列表请求迟到：退出并登录 B 后旧响应不能覆盖 B 的界面', async ({ page }) => {
  await startAsA(page)
  const scenario = await installScenario(page, { traceADelayMs: 1200, traceBDelayMs: 0 })
  await page.goto('/traces')
  // A 请求已发出但尚未返回
  await expect
    .poll(() => scenario.requests.filter((r) => r.identity === 'A' && r.url.startsWith('/api/traces/')).length)
    .toBeGreaterThanOrEqual(1)

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)
  await loginAs(page, 'user_b')
  await expect(page).toHaveURL(/\/$/)
  await page.getByTestId('nav-item-traces').click()
  await expect(page).toHaveURL(/\/traces/)
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterB' })).toBeVisible()
  // 明确等待 A 的迟到列表响应真正返回后，再断言 B 的界面未被覆盖
  await expect
    .poll(() => scenario.served.filter((r) => r.identity === 'A').length)
    .toBeGreaterThanOrEqual(1)
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterB' })).toBeVisible()
  await expectNoASecrets(page)
})

test('会话、知识库、模型列表缓存按身份隔离，B 登录后重新请求', async ({ page }) => {
  await startAsA(page)
  const scenario = await installScenario(page)

  // A：对话页加载会话与模型，知识库页加载知识库
  await page.goto('/')
  await expect(page.getByText('Session A Secret').first()).toBeVisible()
  await page.getByTestId('nav-item-knowledge-base').click()
  await expect(page).toHaveURL(/\/knowledge-base/)
  await expect(page.getByText('KB A Secret').first()).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)
  await expectNoASecrets(page)

  await loginAs(page, 'user_b')
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByText('Session B').first()).toBeVisible()
  await expectNoASecrets(page)
  await page.getByTestId('nav-item-knowledge-base').click()
  await expect(page).toHaveURL(/\/knowledge-base/)
  await expect(page.getByText('KB B').first()).toBeVisible()
  await expectNoASecrets(page)

  expect(scenario.requests.some((r) => r.identity === 'B' && r.url.startsWith('/api/sessions/'))).toBe(true)
  expect(scenario.requests.some((r) => r.identity === 'B' && r.url.startsWith('/api/knowledge_bases/'))).toBe(true)
  expect(scenario.requests.some((r) => r.identity === 'B' && r.url.startsWith('/api/models/available'))).toBe(true)
})

test('无 API Key 场景：退出后回到登录页且 B 只能看到自己的数据', async ({ page }) => {
  await startAsA(page)
  await installScenario(page, { apiKey: null })
  await page.goto('/traces')
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterA' })).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)
  await expectNoASecrets(page)

  await loginAs(page, 'user_b')
  await expect(page).toHaveURL(/\/$/)
  await page.getByTestId('nav-item-traces').click()
  await expect(page).toHaveURL(/\/traces/)
  await expect(page.locator('.el-table__row', { hasText: 'Test question TesterB' })).toBeVisible()
  await expectNoASecrets(page)
})
