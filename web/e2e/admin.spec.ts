import type { Page } from '@playwright/test'
import { dialog, expect, openPo, state, test } from './app'

test.describe.configure({ mode: 'serial' })

const confirm = async (page: Page) => { await dialog(page).getByRole('button', { name: 'Confirm' }).click(); await expect(dialog(page)).toHaveCount(0) }
const openAdmin = async (page: Page) => { await page.getByRole('link', { name: 'Admin' }).click(); await expect(page.getByRole('heading', { name: 'Admin' })).toBeVisible() }

test('a shadow run stops booking for everybody, and going live allows it again', async ({ as }) => {
  const admin = await as('Adam Admin', 'admin')
  await openAdmin(admin)
  await admin.getByRole('button', { name: 'Return to shadow run' }).click()
  await dialog(admin).getByRole('button', { name: 'Cancel' }).click()
  await expect(admin.getByRole('button', { name: 'Return to shadow run' })).toBeVisible()
  await admin.getByRole('button', { name: 'Return to shadow run' }).click()
  await expect(dialog(admin)).toContainText('All booking stops at once')
  await confirm(admin)
  await expect(admin.getByRole('button', { name: 'Go live' })).toBeVisible()

  const boss = await as('Anna Approve', 'approver')
  await expect(boss.getByText('Shadow run.')).toBeVisible()
  await openPo(boss, 'E2E-SHADOW')
  const create = boss.getByRole('button', { name: 'Create in SAP…' })
  await expect(create).toBeDisabled()
  await expect(boss.getByText('Shadow run: key this order by hand')).toBeVisible()

  await admin.getByRole('button', { name: 'Go live' }).click()
  await confirm(admin)
  await expect(admin.getByRole('button', { name: 'Return to shadow run' })).toBeVisible()
  await expect(create).toBeEnabled() // the open page notices by itself
  await create.click()
  await dialog(boss).getByRole('button', { name: 'Create order' }).click()
  await expect(state(boss)).toHaveText('Booked')
})

test('a customer can be moved, but not to automatic before the gate is met', async ({ as }) => {
  const page = await as('Adam Admin', 'admin')
  await openAdmin(page)
  const stage = page.getByLabel('Stage for Northwind Ltd')
  await expect(stage).toHaveValue('shadow')
  await expect(stage.getByRole('option', { name: 'Automatic' })).toBeDisabled()
  await stage.selectOption('approval')
  await dialog(page).getByRole('button', { name: 'Cancel' }).click()
  await expect(stage).toHaveValue('shadow')
  await stage.selectOption('approval')
  await confirm(page)
  await expect(stage).toHaveValue('approval')
  await expect(stage.getByRole('option', { name: 'Automatic' })).toBeDisabled()
})

test('the gate and the switches are kept', async ({ as }) => {
  const page = await as('Adam Admin', 'admin')
  await openAdmin(page)
  await page.getByLabel('Minimum POs').fill('50')
  await page.getByLabel('Field accuracy, %').fill('99.5')
  await page.getByLabel('Spot checks, %').fill('5')
  const save = page.getByRole('button', { name: 'Save' }).first()
  await save.click()
  await expect(save).toBeDisabled()
  const replies = page.locator('.switch', { hasText: 'Automatic replies' })
  await replies.getByRole('button', { name: 'Switch off' }).click()
  await confirm(page)
  await page.reload()
  await expect(page.getByLabel('Minimum POs')).toHaveValue('50')
  await expect(page.getByLabel('Field accuracy, %')).toHaveValue('99.5')
  await expect(page.getByLabel('Spot checks, %')).toHaveValue('5')
  await expect(replies).toContainText('Automatic replies off')
  await replies.getByRole('button', { name: 'Switch on' }).click()
  await confirm(page)
  await expect(replies).toContainText('Automatic replies on')
})

test('a rule that would weaken a check is refused', async ({ as }) => {
  const page = await as('Adam Admin', 'admin')
  await openAdmin(page)
  await page.getByText('Checking rules and alert limits').click()
  const rule = page.locator('form.rule', { hasText: 'Price tolerance percent' }), value = rule.getByRole('textbox')
  const before = await value.inputValue()
  await value.fill('{')
  await rule.getByRole('button', { name: 'Save' }).click()
  await expect(rule.getByRole('alert')).toHaveText('This is not valid JSON')
  await value.fill('90')
  await rule.getByRole('button', { name: 'Save' }).click()
  await expect(rule.getByRole('alert')).toHaveText('This value is not allowed')
  await page.reload()
  await page.getByText('Checking rules and alert limits').click()
  await expect(value).toHaveValue(before)
})
