/**
 * End-to-end verification of the dashboard against a running API.
 *
 * It drives the real page: types a question, scopes it, runs a comparison, saves
 * and re-runs a test query, adds and removes an evaluation case, and measures
 * horizontal overflow at four viewports. Anything it creates it also deletes, so a
 * run against a deployed API leaves no residue.
 *
 *   cd frontend
 *   BASE=http://localhost:5173 npm run verify
 *
 * BASE must serve the app with /api reaching an API that has a corpus. Exit code
 * is 1 when any assertion fails.
 */
import { chromium } from 'playwright'
import fs from 'node:fs'

const BASE = process.env.BASE || 'http://localhost:5173'
const OUT = process.env.OUT || '/tmp/rag-verify'
const QUESTION = process.env.QUESTION || 'How do dependencies with yield work?'
fs.mkdirSync(OUT, { recursive: true })

const problems = []
const check = (condition, message) => {
  if (!condition) problems.push(message)
}

// A failure is only diagnosable if it carries what the page said. Any error banner
// on screen is collected with the failing assertion.
// A fixed sleep is a guess about a remote instance's latency. Poll the state the
// action should produce instead, and fail with the page's own error text.
async function waitFor(page, predicate, message, timeoutMs = 30000) {
  const started = Date.now()
  let last = null
  while (Date.now() - started < timeoutMs) {
    last = await predicate()
    if (last) return true
    await page.waitForTimeout(500)
  }
  const banner = await bannerText(page)
  problems.push(`${message}${banner ? `: ${banner}` : ''}`)
  return false
}

async function bannerText(page) {
  const banners = await page.locator('.banner-bad').allTextContents().catch(() => [])
  return banners.map((text) => text.replace(/\s+/g, ' ').trim()).join(' / ')
}

const browser = await chromium.launch()

async function open(width, height) {
  const context = await browser.newContext({ viewport: { width, height } })
  const page = await context.newPage()
  page.on('console', (message) => {
    if (message.type() === 'error') problems.push(`console error at ${width}x${height}: ${message.text()}`)
  })
  page.on('pageerror', (error) => problems.push(`page error at ${width}x${height}: ${error.message}`))
  return page
}

const page = await open(1440, 900)
await page.goto(BASE, { waitUntil: 'networkidle' })
await page.waitForFunction(() => document.body.innerText.includes('Chunks'), null, { timeout: 45000 })

const stats = (await page.textContent('.hero-stats')).replace(/\s+/g, ' ').trim()
console.log('corpus:', stats)
check(!/Documents–/.test(stats), 'the corpus counts did not load')

// Scope: one chip per collection plus "Every collection".
const chips = await page.locator('.scope .chip').allTextContents()
console.log('scope chips:', chips.length)
const scoped = chips.find((label) => label !== 'Every collection')
if (scoped) {
  await page.locator('.scope .chip', { hasText: scoped.split(' · ')[0] }).first().click()
}

// Heading filter reaches the API and comes back on the answer.
await page.fill('#heading', 'yield')
await page.fill('#question', QUESTION)
await page.locator('.ask label.toggle input[type=checkbox]').check()
await page.getByRole('button', { name: /^Retrieve$/ }).click()
await page.waitForSelector('.passage', { timeout: 90000 })
const passages = await page.locator('.passage').count()
const pills = await page.locator('.head-meta .pill').allTextContents()
console.log('passages:', passages, '| pills:', pills.join(' | '))
check(passages > 0, 'no passages rendered for a scoped retrieval')
check(pills.some((pill) => /heading contains/.test(pill)), 'the heading filter was not reported on the answer card')

// Comparison: one column per configuration, each with a would-answer verdict.
await page.getByRole('button', { name: /Compare configurations/ }).click()
await page.waitForSelector('.compare-col', { timeout: 90000 })
const columns = await page.locator('.compare-col').count()
const labels = await page.locator('.compare-label').allTextContents()
const verdicts = await page.locator('.compare-head .pill').allTextContents()
console.log('comparison:', columns, labels.join(','), '|', verdicts.join(','))
check(columns >= 2, `expected at least 2 comparison columns, got ${columns}`)
check(verdicts.every((verdict) => /would (answer|refuse)/.test(verdict)), 'a comparison column had no verdict')

// Saved query: save, run, then delete so nothing is left behind.
const label = `verify ${Date.now()}`
await page.fill('.save-row input', label)
await page.getByRole('button', { name: /Save the current question/ }).click()
await page.waitForSelector('.banner-ok', { timeout: 45000 })
const row = page.locator('table.rt tr', { hasText: label })
await row.getByRole('button', { name: 'Run' }).click()
await page.waitForSelector('.saved-run', { timeout: 90000 })
console.log('saved run:', (await page.locator('.saved-run .run-meta').textContent()).replace(/\s+/g, ' ').trim())
await row.getByRole('button', { name: 'Delete' }).click()
await waitFor(page, async () => (await page.locator('table.rt tr', { hasText: label }).count()) === 0,
  'the saved query was not removed')

// Evaluation case: add, confirm it is listed, then remove it.
const dataset = page.locator('.card', { has: page.locator('h2', { hasText: 'Evaluation dataset' }) })
const caseQuestion = `verification probe ${Date.now()}`
await dataset.locator('input').nth(0).fill(caseQuestion)
await dataset.locator('input').nth(1).fill('tutorial/dependencies/dependencies-with-yield.md')
await dataset.locator('input').nth(2).fill('yield')
await page.getByRole('button', { name: 'Add case' }).click()
await page.waitForSelector('text=Added case', { timeout: 45000 })
const caseRow = dataset.locator('table.rt tr', { hasText: caseQuestion })
await waitFor(page, async () => (await caseRow.count()) === 1, 'the evaluation case was not listed after adding it')
await caseRow.getByRole('button', { name: 'Remove' }).click()
await waitFor(page, async () => (await dataset.locator('table.rt tr', { hasText: caseQuestion }).count()) === 0,
  'the evaluation case was not removed')

// File upload control must exist for ingestion.
check((await page.locator('input[type=file]').count()) >= 1, 'no file upload control')

await page.screenshot({ path: `${OUT}/desktop-1440.png`, fullPage: true })

// Responsive sweep: nothing may extend past the viewport.
for (const [width, height] of [[320, 568], [390, 844], [768, 1024], [1440, 900]]) {
  const view = await open(width, height)
  await view.goto(BASE, { waitUntil: 'networkidle' })
  await view.waitForTimeout(700)
  const measured = await view.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    past: [...document.querySelectorAll('*')]
      .filter((element) => element.getBoundingClientRect().right > window.innerWidth + 1)
      .slice(0, 5)
      .map((element) => `${element.tagName}.${element.className}`),
  }))
  console.log(`${width}x${height}:`, JSON.stringify(measured))
  check(
    measured.scrollWidth <= measured.innerWidth + 1,
    `horizontal overflow at ${width}x${height}: ${measured.scrollWidth} > ${measured.innerWidth} (${measured.past.join(' ')})`
  )
  await view.screenshot({ path: `${OUT}/viewport-${width}.png`, fullPage: true })
  await view.context().close()
}

await browser.close()
if (problems.length) {
  console.log(`FAILED with ${problems.length} problem(s):\n${problems.map((item) => ` - ${item}`).join('\n')}`)
  process.exit(1)
}
console.log(`OK: ${BASE} passed every check; screenshots in ${OUT}`)
