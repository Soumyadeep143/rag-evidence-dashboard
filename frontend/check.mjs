import { chromium } from 'playwright'
import fs from 'node:fs'

const BASE = process.env.BASE || 'http://localhost:5173'
const OUT = '/tmp/shots'
fs.mkdirSync(OUT, { recursive: true })

const problems = []
const browser = await chromium.launch()

async function page(width, height) {
  const context = await browser.newContext({ viewport: { width, height } })
  const p = await context.newPage()
  p.on('console', (msg) => { if (msg.type() === 'error') problems.push(`console ${width}x${height}: ${msg.text()}`) })
  p.on('pageerror', (err) => problems.push(`pageerror ${width}x${height}: ${err.message}`))
  return p
}

// --- interaction pass at desktop width ---
const p = await page(1440, 900)
await p.goto(BASE, { waitUntil: 'networkidle' })
await p.waitForFunction(() => document.body.innerText.includes('Chunks'), null, { timeout: 30000 })
const docs = await p.textContent('.hero-stats')
console.log('hero stats:', docs.replace(/\s+/g, ' ').trim())

// scope chips: two collections exist, so the picker must be there
const chips = await p.locator('.scope .chip').allTextContents()
console.log('scope chips:', JSON.stringify(chips))
if (chips.length < 3) problems.push('scope picker did not render both collections')

await p.locator('.scope .chip', { hasText: 'fastapi-docs' }).first().click()
await p.fill('#question', 'How do dependencies with yield work?')
await p.locator('.ask label.toggle input[type=checkbox]').check()
await p.getByRole('button', { name: /^Retrieve$/ }).click()
await p.waitForSelector('.passage', { timeout: 60000 })
const passages = await p.locator('.passage').count()
const scopedPill = await p.locator('.head-meta .pill', { hasText: 'scoped to' }).textContent()
console.log('passages:', passages, '| scope pill:', scopedPill.trim())
if (passages < 1) problems.push('no passages rendered for a scoped retrieval')

// comparison
await p.getByRole('button', { name: /Compare configurations/ }).click()
try {
  await p.waitForSelector('.compare-col', { timeout: 20000 })
} catch (err) {
  const banner = await p.locator('.banner-bad').allTextContents()
  console.log('compare failed; banners:', JSON.stringify(banner))
  console.log('problems so far:', JSON.stringify(problems))
  await p.screenshot({ path: `${OUT}/compare-failure.png`, fullPage: true })
  throw err
}
const cols = await p.locator('.compare-col').count()
const labels = await p.locator('.compare-label').allTextContents()
console.log('compare columns:', cols, labels.join(','))
if (cols !== 3) problems.push(`expected 3 comparison columns, got ${cols}`)

// save the question as a test query, then run it
await p.fill('.save-row input', 'yield probe')
await p.getByRole('button', { name: /Save the current question/ }).click()
await p.waitForSelector('.banner-ok', { timeout: 30000 })
await p.locator('table.rt tr', { hasText: 'yield probe' }).getByRole('button', { name: 'Run' }).click()
await p.waitForSelector('.saved-run', { timeout: 60000 })
const savedRun = await p.locator('.saved-run .run-meta').textContent()
console.log('saved run:', savedRun.replace(/\s+/g, ' ').trim())

// evaluation dataset: add a case, then export links must exist
await p.fill('.card:has(h2:text("Evaluation dataset")) input >> nth=0', 'How do I add a custom response header?')
await p.fill('.card:has(h2:text("Evaluation dataset")) input >> nth=1', 'advanced/response-headers.md')
await p.fill('.card:has(h2:text("Evaluation dataset")) input >> nth=2', 'headers')
await p.getByRole('button', { name: 'Add case' }).click()
await p.waitForSelector('text=Added case', { timeout: 30000 })
const exportLinks = await p.locator('a', { hasText: /Export run/ }).count()
console.log('export links:', exportLinks)

// corpus panel: file upload control present
const fileInput = await p.locator('input[type=file]').count()
console.log('file inputs:', fileInput)
if (fileInput < 1) problems.push('file upload control missing')

await p.screenshot({ path: `${OUT}/desktop-1440.png`, fullPage: true })

// --- responsive sweep ---
for (const [w, h] of [[320, 568], [390, 844], [768, 1024], [1440, 900]]) {
  const q = await page(w, h)
  await q.goto(BASE, { waitUntil: 'networkidle' })
  await q.waitForTimeout(600)
  const overflow = await q.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    inner: window.innerWidth,
    wide: [...document.querySelectorAll('*')]
      .filter((el) => el.getBoundingClientRect().right > window.innerWidth + 1)
      .slice(0, 5)
      .map((el) => `${el.tagName}.${el.className}`),
  }))
  console.log(`${w}x${h}:`, JSON.stringify(overflow))
  if (overflow.scrollWidth > overflow.inner + 1) problems.push(`horizontal overflow at ${w}x${h}: ${overflow.scrollWidth} > ${overflow.inner} ${overflow.wide.join(' ')}`)
  await q.screenshot({ path: `${OUT}/viewport-${w}.png`, fullPage: true })
  await q.context().close()
}

await browser.close()
console.log(problems.length ? `PROBLEMS:\n${problems.join('\n')}` : 'NO PROBLEMS')
