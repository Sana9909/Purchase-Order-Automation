import { expect, test as base, type Browser, type Page } from '@playwright/test'

export type Role = 'viewer' | 'reviewer' | 'approver' | 'admin'

/** Every page a test opens must stay free of script errors, blocked content and server errors. */
function watch(page: Page, problems: string[]) {
  page.on('pageerror', e => problems.push(`script error: ${e.message}`))
  page.on('console', m => { if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) problems.push(`console: ${m.text()}`) })
  page.on('response', r => { if (r.status() >= 500) problems.push(`${r.status()} from ${r.url()}`) })
}

export const test = base.extend<{ as: (name: string, ...roles: Role[]) => Promise<Page> }>({
  /** Signs a person in, in a browser window of their own. */
  as: async ({ browser }: { browser: Browser }, use, info) => {
    const problems: string[] = [], pages: Page[] = []
    await use(async (name, ...roles) => {
      const { baseURL, locale, timezoneId, viewport } = info.project.use
      const page = await (await browser.newContext({ baseURL, locale, timezoneId, viewport })).newPage()
      pages.push(page)
      watch(page, problems)
      await page.goto('/')
      await page.getByLabel('Name').fill(name)
      for (const r of ['viewer', 'reviewer', 'approver', 'admin'] as Role[]) await page.getByRole('checkbox', { name: new RegExp(`^${r}$`, 'i') }).setChecked(roles.includes(r))
      await page.getByRole('button', { name: 'Sign in' }).click()
      await expect(page.getByText(name, { exact: true })).toBeVisible()
      return page
    })
    if (info.status !== info.expectedStatus) for (const [i, p] of pages.entries()) await info.attach(`window-${i + 1}`, { body: await p.screenshot(), contentType: 'image/png' })
    for (const p of pages) await p.context().close()
    expect(problems).toEqual([])
  },
})

export { expect }

export async function openPo(page: Page, po: string) {
  await page.getByRole('link', { name: 'Orders', exact: true }).click()
  await page.getByLabel('Search orders').fill(po)
  await page.getByRole('link', { name: po, exact: true }).click()
  await expect(page.getByRole('heading', { name: po, level: 1 })).toBeVisible()
}

/** The state shown beside the PO number. */
export const state = (page: Page) => page.locator('header.bar .tag').first()
export const dialog = (page: Page) => page.getByRole('dialog')
