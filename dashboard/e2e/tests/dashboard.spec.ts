import { expect, test } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { TOKEN_FILE } from '../fixtures/paths'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const ARTIFACTS_DIR = path.resolve(HERE, '..', '..', '..', 'artifacts', 'e2e', 'screenshots')
fs.mkdirSync(ARTIFACTS_DIR, { recursive: true })

function readToken(): string {
  // Seeded by run_server.py for this isolated fixture only; never a real
  // machine credential, and never logged or screenshotted.
  return fs.readFileSync(TOKEN_FILE, 'utf-8').trim()
}

// Chrome logs both console errors and CSP violations to the console at
// 'error' level, so one listener catches both; a bare page crash shows up
// as 'pageerror'. Fail loudly instead of silently passing a broken page.
function trackPageHealth(page: import('@playwright/test').Page) {
  const problems: string[] = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') problems.push(`console.error: ${msg.text()}`)
  })
  page.on('pageerror', (err) => problems.push(`pageerror: ${err.message}`))
  return problems
}

// Chrome's own "Failed to load resource" console.error fires for any
// non-2xx fetch response, including ones the app already handles via its
// own error/401 UI (e.g. unauthenticated polling, a rejected bad token, a
// rejected invalid-settings save). That one known, expected category is
// filtered out; anything else still fails the test.
function assertNoUnexpectedProblems(problems: string[]) {
  const unexpected = problems.filter((p) => !/Failed to load resource.*(401|400)/i.test(p))
  expect(unexpected, unexpected.join('\n')).toEqual([])
}

async function signIn(page: import('@playwright/test').Page) {
  await page.getByLabel('Local proxy token').fill(readToken())
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
}

async function openTab(page: import('@playwright/test').Page, name: string) {
  await page.getByRole('tab', { name }).click()
}

test.describe('dashboard', () => {
  test('overview renders with seeded data, no console/CSP errors', async ({ page }) => {
    const problems = trackPageHealth(page)
    await page.goto('/dashboard')
    await expect(page.getByRole('heading', { name: /Routewise/ })).toBeVisible()
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })

    // Seeded ledger has >0 calls; the metric card must reflect real server data.
    const callsCard = page.locator('.metrics-grid').getByText('Model calls').locator('..')
    await expect(callsCard).toBeVisible()
    const callsValue = await page.locator('.metrics-grid').first().textContent()
    expect(callsValue).not.toMatch(/Model calls\s*0\b/)

    await expect(page.getByRole('heading', { name: 'Spend over time' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Routed models' })).toBeVisible()

    await openTab(page, 'Activity')
    await expect(page.getByRole('heading', { name: 'Activity log' })).toBeVisible()
    await expect(page.locator('.activity-log table tbody tr').first()).toBeVisible()

    assertNoUnexpectedProblems(problems)
  })

  test('sign-in rejects a bad token with a visible 401 error', async ({ page }) => {
    const problems = trackPageHealth(page)
    await page.goto('/dashboard')
    await page.getByLabel('Local proxy token').fill('not-the-real-token')
    await page.getByRole('button', { name: 'Sign in' }).click()
    await expect(page.getByRole('alert')).toContainText(/invalid token/i)
    await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)

    // The real console.error from the failed fetch is expected; filter that
    // one known, handled rejection out and still fail on anything else.
    assertNoUnexpectedProblems(problems)
  })

  test('activity log filter narrows the visible rows', async ({ page }) => {
    await page.goto('/dashboard')
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })
    await openTab(page, 'Activity')
    const rows = page.locator('.activity-log table tbody tr')
    const before = await rows.count()
    expect(before).toBeGreaterThan(0)

    await page.getByLabel('Kind').selectOption('decision')
    const after = await rows.count()
    expect(after).toBeGreaterThan(0)
    expect(after).toBeLessThanOrEqual(before)
    for (const pill of await page.locator('.activity-log table tbody tr .pill--decision').all()) {
      await expect(pill).toContainText('decision')
    }
  })

  test('settings form validates inline and round-trips a save', async ({ page }) => {
    const problems = trackPageHealth(page)
    await page.goto('/dashboard')
    await signIn(page)
    await openTab(page, 'Settings')
    const modelField = page.getByLabel('Jev decision model')
    await expect(modelField).toBeVisible()

    // Invalid: the regex rejects spaces/punctuation outside . _ : / + -
    await modelField.fill('bad model!')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Fix the highlighted fields before saving.')).toBeVisible()
    await expect(modelField).toHaveAttribute('aria-invalid', 'true')

    // Valid: fix it and the save round-trips through the real server.
    const newModel = 'typesafe/jev-e2e-test'
    await modelField.fill(newModel)
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText(/Routes saved/)).toBeVisible()
    await expect(modelField).not.toHaveAttribute('aria-invalid', 'true')

    await page.reload()
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })
    // The session itself is client-side and does not survive a full reload
    // (by design -- the server never claims the cookie proves identity
    // without a fresh token submission); sign in again and check the save
    // round-tripped through the real server, not just local state.
    await signIn(page)
    await openTab(page, 'Settings')
    await expect(page.getByLabel('Jev decision model')).toHaveValue(newModel)

    assertNoUnexpectedProblems(problems)
  })

  test('sign-out returns to the login form', async ({ page }) => {
    await page.goto('/dashboard')
    await signIn(page)
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('heading', { name: 'Local management session' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)
  })

  test('tabs switch sections and support arrow-key navigation', async ({ page }) => {
    await page.goto('/dashboard')
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })

    const overviewTab = page.getByRole('tab', { name: 'Overview' })
    const activityTab = page.getByRole('tab', { name: 'Activity' })
    await expect(overviewTab).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('heading', { name: 'Spend over time' })).toBeVisible()

    await openTab(page, 'Activity')
    await expect(activityTab).toHaveAttribute('aria-selected', 'true')
    await expect(overviewTab).toHaveAttribute('aria-selected', 'false')
    await expect(page.getByRole('heading', { name: 'Spend over time' })).toHaveCount(0)

    // Arrow-key roving tabindex: focus is already on "Activity" after the
    // click above, so ArrowRight should move to and select "Model Evolution"
    // (the tab immediately after Activity in TAB_IDS).
    await page.keyboard.press('ArrowRight')
    await expect(page.getByRole('tab', { name: 'Model Evolution' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('tab', { name: 'Model Evolution' })).toBeFocused()
  })

  test('full-page screenshot for visual review', async ({ page }, testInfo) => {
    await page.goto('/dashboard')
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })
    await signIn(page)
    await openTab(page, 'Integrations')
    await expect(page.getByRole('heading', { name: 'Integrations' })).toBeVisible()
    const width = testInfo.project.use.viewport?.width ?? 0
    await page.screenshot({ path: path.join(ARTIFACTS_DIR, `dashboard-${width}.png`), fullPage: true })
  })

  test('Model Evolution tab renders the gate-5 fixture rate and delta', async ({ page }, testInfo) => {
    const problems = trackPageHealth(page)
    await page.goto('/dashboard')
    await expect(page.getByText('Loading statistics…')).toHaveCount(0, { timeout: 10_000 })
    await signIn(page)
    await openTab(page, 'Model Evolution')
    await expect(page.getByRole('tab', { name: 'Model Evolution' })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByText('Loading evolution metrics…')).toHaveCount(0, { timeout: 10_000 })

    // Seeded by run_server.py's seed_evolution_outcomes(): scaled 3x from the
    // plan's A=3,R=1,unknown=6 fixture so both windows clear the dashboard's
    // real default min_sample=10, but the displayed rate/coverage/delta are
    // identical: 75% first-pass rate, 40% coverage, +25 pp vs. the prior window.
    await expect(page.getByText('75%')).toBeVisible()
    await expect(page.getByText('40% (12/30)')).toBeVisible()
    await expect(page.getByText('+25 pp')).toBeVisible()
    // The null-rate/null-delta row (anthropic/claude-sonnet-5-5, unknown-only).
    await expect(page.getByText('no verdicts yet')).toBeVisible()
    await expect(page.getByText('insufficient data')).toBeVisible()

    const width = testInfo.project.use.viewport?.width ?? 0
    await page.screenshot({ path: path.join(ARTIFACTS_DIR, `evolution-${width}.png`), fullPage: true })

    assertNoUnexpectedProblems(problems)
  })
})
