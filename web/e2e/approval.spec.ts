import { dialog, expect, openPo, state, test } from './app'

test('an approver creates the order in SAP, once, after confirming', async ({ as }) => {
  const page = await as('Anna Approve', 'approver')
  await openPo(page, 'E2E-APPROVE')
  const create = page.getByRole('button', { name: 'Create in SAP…' })
  await create.click()
  await expect(dialog(page)).toContainText('Acme Tools GmbH, PO E2E-APPROVE, 1 line, 1,000.00 EUR')
  await dialog(page).getByRole('button', { name: 'Cancel' }).click()
  await expect(state(page)).toHaveText('Awaiting approval')

  const sent: string[] = []
  page.on('request', r => { if (r.url().endsWith('/approve')) sent.push(r.url()) })
  await create.click()
  await dialog(page).getByRole('button', { name: 'Create order' }).dblclick()
  await expect(state(page)).toHaveText('Booked')
  await expect(page.getByText(/^SAP order \d+$/)).toBeVisible()
  expect(sent).toHaveLength(1)
  await expect(create).toHaveCount(0)
  await expect(page.getByLabel('PO number')).not.toBeEditable()

  await page.getByRole('link', { name: 'Orders', exact: true }).click()
  await page.getByLabel('Search orders').fill('E2E-APPROVE')
  await expect(page.getByRole('row', { name: /E2E-APPROVE/ })).toContainText('Anna Approve')
})

test('an edited order must be simulated again before it can be booked', async ({ as }) => {
  const page = await as('Anna Approve', 'approver')
  await openPo(page, 'E2E-EDIT')
  await expect(page.getByRole('button', { name: 'Create in SAP…' })).toBeVisible()
  await page.getByLabel('Quantity, line 1').fill('800')
  await expect(page.getByRole('button', { name: 'Create in SAP…' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Save and simulate' }).click()
  await expect(state(page)).toHaveText('Needs review') // 800 × 2.50 is not the stated amount
  await expect(page.getByRole('button', { name: 'Create in SAP…' })).toHaveCount(0)
})

test('an approver sends an order back with a note', async ({ as }) => {
  const page = await as('Anna Approve', 'approver')
  await openPo(page, 'E2E-BACK')
  await page.getByRole('button', { name: 'Send back…' }).click()
  await dialog(page).getByLabel('What needs checking?').fill('Ask for the delivery date')
  await dialog(page).getByRole('button', { name: 'Send back' }).click()
  await expect(state(page)).toHaveText('Needs review')
  await expect(page.locator('.reasons')).toContainText('Ask for the delivery date')
})

test('each role sees only what it may do', async ({ as }) => {
  const viewer = await as('Vera Viewer', 'viewer')
  await openPo(viewer, 'E2E-ROLES')
  await expect(viewer.getByLabel('PO number')).not.toBeEditable()
  await expect(viewer.locator('footer.actions button')).toHaveCount(0)
  await expect(viewer.getByRole('link', { name: 'Admin' })).toHaveCount(0)
  await viewer.goto('/#/admin')
  await expect(viewer.getByRole('heading', { name: 'Dashboard' })).toBeVisible()

  // An admin sets the rules but cannot book.
  const admin = await as('Adam Admin', 'admin')
  await openPo(admin, 'E2E-ROLES')
  await expect(admin.locator('footer.actions button')).toHaveCount(0)

  const reviewer = await as('Rita Review', 'reviewer')
  await openPo(reviewer, 'E2E-ROLES')
  await expect(reviewer.getByRole('button', { name: 'Reject…' })).toBeVisible()
  await expect(reviewer.getByRole('button', { name: /Create in SAP|Send back/ })).toHaveCount(0)
})

test('an account without a role gets no data', async ({ as }) => {
  const page = await as('Vera Viewer', 'viewer')
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  for (const r of ['approver', 'admin']) await page.getByRole('checkbox', { name: r }).uncheck()
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('alert')).toContainText('no role')
  await expect(page.getByRole('navigation')).toHaveCount(0)
})
