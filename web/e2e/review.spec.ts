import { dialog, expect, openPo, state, test } from './app'

test('a reviewer corrects a misread order and it goes on to approval', async ({ as }) => {
  const page = await as('Rita Review', 'reviewer')
  await page.getByRole('link', { name: 'Tasks', exact: true }).click()
  await page.getByRole('link', { name: 'PO-7002' }).click()
  await expect(state(page)).toHaveText('Needs review')
  await expect(page.getByRole('heading', { name: /points? to check/ })).toBeVisible()
  const amount = page.getByLabel('Line amount, line 1'), sku = page.getByLabel('Item number, line 2')
  await expect(sku).toHaveValue('ACM-55')
  await expect(sku).toHaveAttribute('aria-invalid', 'true')

  await amount.fill('2500.00')
  await sku.fill('WASHER-5')
  await page.getByLabel('Total', { exact: true }).fill('2680.00')
  await expect(page.getByLabel('Remember item numbers for this customer')).toBeChecked()
  await page.getByRole('button', { name: 'Save and simulate' }).click()

  await expect(state(page)).toHaveText('Awaiting approval')
  await expect(page.getByRole('heading', { name: 'SAP simulation' })).toBeVisible()
  await expect(sku).toHaveValue('WASHER-5')
  await page.getByText('History').click()
  await expect(page.getByText(/Rita Review: Item number \(line 2\): ACM-55 → WASHER-5/)).toBeVisible()
  // A reviewer checks. Only an approver books.
  await expect(page.getByRole('button', { name: /Create in SAP/ })).toHaveCount(0)
})

test('choosing a field marks where it was read in the PDF', async ({ as }) => {
  const page = await as('Vera Viewer', 'viewer')
  await openPo(page, 'PO-7001')
  const sheet = page.getByRole('img', { name: 'Page 1' })
  await expect(sheet).toBeVisible()
  await expect.poll(() => sheet.evaluate((c: HTMLCanvasElement) => new Set(c.getContext('2d')!.getImageData(0, 0, c.width, c.height).data).size)).toBeGreaterThan(2) // drawn, not blank
  await expect(page.locator('.mark')).toHaveCount(0)
  await page.getByLabel('PO number').focus()
  await expect(page.locator('.mark').first()).toBeInViewport()
  await page.getByRole('tab', { name: 'Email' }).click()
  await expect(page.getByText('Sender verified')).toBeVisible()
})

test('a German order is read and its table is shown', async ({ as }) => {
  const page = await as('Vera Viewer', 'viewer')
  await openPo(page, 'DE-88')
  await expect(page.getByLabel('Quantity, line 1')).toHaveValue(/^1[.,]?000/)
  await page.getByLabel('PO number').focus()
  await expect(page.locator('table.grid td.on')).toHaveText('DE-88')
})

test('an order from a sender who failed the check needs a stated reason', async ({ as }) => {
  const page = await as('Rita Review', 'reviewer')
  await openPo(page, 'PO-7003')
  await expect(state(page)).toHaveText('Needs review')
  await expect(page.locator('.reasons .alarm').first()).toBeVisible()
  await expect(page.locator('.reasons input[type=checkbox]')).toHaveCount(0) // a reviewer cannot accept warnings
  await page.getByRole('link', { name: '← Tasks' }).click()
  await expect(page.getByRole('heading', { name: 'Tasks' })).toBeVisible()

  const boss = await as('Anna Approve', 'approver')
  await openPo(boss, 'PO-7003')
  const accept = boss.getByRole('checkbox', { name: /^Accept:/ })
  await accept.first().check()
  await boss.getByRole('button', { name: 'Accept 1 selected…' }).click()
  await expect(dialog(boss)).toContainText('Confirm with the customer first')
  await expect(dialog(boss).getByRole('button', { name: 'Accept' })).toBeDisabled()
  await dialog(boss).getByRole('button', { name: 'Cancel' }).click()
  await expect(state(boss)).toHaveText('Needs review')
})

test('a rejected order needs a reason and is final', async ({ as }) => {
  const page = await as('Rita Review', 'reviewer')
  await openPo(page, 'E2E-REJECT')
  await page.getByRole('button', { name: 'Reject…' }).click()
  const ok = dialog(page).getByRole('button', { name: 'Reject' })
  await expect(ok).toBeDisabled()
  await dialog(page).getByLabel('Reason').fill('Ordered twice')
  await ok.click()
  await expect(state(page)).toHaveText('Rejected')
  await expect(page.getByLabel('PO number')).not.toBeEditable()
  await expect(page.getByRole('button', { name: /Reject|Simulate|Create/ })).toHaveCount(0)
})

test('an order the customer cancelled is closed', async ({ as }) => {
  const page = await as('Rita Review', 'reviewer')
  await openPo(page, 'E2E-CLOSED')
  await page.getByRole('button', { name: 'Cancelled by customer…' }).click()
  await dialog(page).getByLabel('How did they tell you?').fill('By phone')
  await dialog(page).getByRole('button', { name: 'Mark as cancelled' }).click()
  await expect(state(page)).toHaveText('Cancelled')
})

test('two people cannot work on one order at the same time', async ({ as }) => {
  const first = await as('Rita Review', 'reviewer'), second = await as('Sam Second', 'reviewer')
  await openPo(first, 'E2E-LOCK')
  await expect(first.getByLabel('PO number')).toBeEditable()
  await openPo(second, 'E2E-LOCK')
  await expect(second.getByText('Rita Review is working on this')).toBeVisible()
  await expect(second.getByLabel('PO number')).not.toBeEditable()
  await expect(second.getByRole('button', { name: 'Reject…' })).toHaveCount(0)

  // Leaving the page frees the order for the next person.
  const freed = first.waitForResponse(r => r.url().endsWith('/release'))
  await first.getByRole('link', { name: '← Tasks' }).click()
  await freed
  await second.getByRole('link', { name: '← Tasks' }).click()
  await openPo(second, 'E2E-LOCK')
  await expect(second.getByLabel('PO number')).toBeEditable()
})

test('a damaged file is reported, not hidden', async ({ as }) => {
  const page = await as('Rita Review', 'reviewer')
  await page.getByRole('link', { name: 'Mailbox' }).click()
  await page.getByRole('link', { name: 'Purchase order scan' }).click()
  await expect(page.getByText(/cannot be processed/)).toBeVisible()
})

test('an enquiry is answered and the reply is shown', async ({ as }) => {
  const page = await as('Vera Viewer', 'viewer')
  await page.getByRole('link', { name: 'Mailbox' }).click()
  await page.getByRole('link', { name: 'Availability', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Replies' })).toBeVisible()
  await expect(page.getByText(/NUT-20: .* available/)).toBeVisible()
})

test('a person answers an email from the app, and the task is closed', async ({ as }) => {
  const page = await as('Rita Reviewer', 'reviewer')
  await page.getByRole('link', { name: 'Mailbox' }).click()
  await page.getByRole('link', { name: 'Please cancel PO-6990' }).click()
  await expect(page.getByText('The customer wants to cancel an order')).toBeVisible()
  await page.getByRole('button', { name: 'Reply…' }).click()
  await expect(dialog(page).getByRole('button', { name: 'Send' })).toBeDisabled()
  await dialog(page).getByLabel('Message').fill('We have cancelled your order.')
  await dialog(page).getByRole('button', { name: 'Send' }).click()
  await expect(page.getByRole('heading', { name: 'Replies' })).toBeVisible()
  await expect(page.getByText('We have cancelled your order.')).toBeVisible()
  await expect(page.getByText('Sent', { exact: true })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('The customer wants to cancel an order')).toBeHidden()
})

test('a person writes a new email and sees it under Sent', async ({ as }) => {
  const page = await as('Rita Reviewer', 'reviewer')
  await page.getByRole('link', { name: 'Mailbox' }).click()
  await page.getByRole('button', { name: 'New email…' }).click()
  await dialog(page).getByLabel('Message').fill('We are closed on Friday.')
  await dialog(page).getByLabel('Subject').fill('Opening hours')
  await dialog(page).getByLabel('To', { exact: true }).fill('buyer')
  await dialog(page).getByRole('button', { name: 'Send' }).click()
  await expect(dialog(page).getByText('Enter one email address')).toBeVisible()
  await dialog(page).getByLabel('To', { exact: true }).fill('buyer@acme.example')
  await dialog(page).getByRole('button', { name: 'Send' }).click()
  const row = page.getByRole('row').filter({ hasText: 'Opening hours' })
  await expect(row).toContainText('buyer@acme.example')
  await expect(row).toContainText('A person')
  await expect(row.getByText('Sent', { exact: true })).toBeVisible({ timeout: 20_000 })
})

test('the reports show results, quality and SAP figures', async ({ as }) => {
  const page = await as('Vera Viewer', 'viewer')
  await page.getByRole('link', { name: 'Reports' }).click()
  for (const h of ['Emails by result', 'SAP']) await expect(page.getByRole('heading', { name: h, exact: true })).toBeVisible()
  for (const t of ['Booked with no human touch', 'Fields read correctly', 'In manual review', 'Simulations']) await expect(page.getByText(t)).toBeVisible()
  await page.getByRole('link', { name: 'Mailbox' }).click()
  await expect(page.getByRole('button', { name: 'New email…' })).toBeHidden()
})
