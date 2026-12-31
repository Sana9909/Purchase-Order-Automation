# Deployment and go-live

## Needed from the client

| Item | Where it goes |
|---|---|
| Azure subscription and region | `infra/<env>.tfvars` |
| Mailbox, and the server name in its `Authentication-Results` header | `mailbox`, `trusted_authserv_id` |
| Which SAP system, OData services, user, order type, sales area, allowed call rate | `sap`, Key Vault |
| Customers, ship-to addresses, materials and part-number mapping | CSV files, see `templates/` |
| LLM model approved for this data, with its region | `model` |
| Retention period | `retention_days` (nothing is deleted until set; add 14 days of blob recovery) |
| Gate numbers: minimum POs, accuracy, spot-check share | Admin screen |
| Uptime, data loss and recovery targets; on-call people | `alert_emails`, `docs/runbooks.md` |
| 200 or more real POs with correct answers | accuracy test |

## Set up an environment

Do all of this for staging first, with a test mailbox and the SAP sandbox.

1. Create a storage account for Terraform state, and a service principal for GitHub with federated credentials.
2. Copy `infra/example.tfvars` to `infra/<env>.tfvars` and fill it in. Run `terraform init`, `plan`, `apply`. The apps cannot start until step 5.
3. Add the secrets `graph-client-state` (from `terraform output -raw graph_client_state`), `sap-user` and `sap-password` to the Key Vault. It has no public access, so do this from inside the network.
4. In Exchange Online, give the identity `app_identity_client_id` read and send rights on **this mailbox only** (RBAC for Applications: `Application Mail.Read`, `Application Mail.Send`, with a management scope). Do not grant tenant-wide Graph mail permissions. Confirm that change notifications work with this grant; if they do not, polling still finds every email within a minute.
5. Create the GitHub environment and its variables from `terraform output`, then run **Deploy**. Add required reviewers to `production`.
6. Ask the SAP team to allow `outbound_ip`. If SAP is on-premises, connect the network by VPN or ExpressRoute.
7. In Entra, open the enterprise application and assign people to viewer, reviewer, approver or admin.
8. Load the master data: `poauto import-master <folder>`, in a container job like the migration. Repeat it whenever SAP data changes; daily is sensible.

## Checks before production

- [ ] SAP sandbox: simulate, create, find and status each work, with the client's fields, taxes, units and customer pricing.
- [ ] SAP sandbox: cut the connection during a create. One order exists and the app finds it.
- [ ] `poauto evaluate <folder>` meets the agreed accuracy. Put its thresholds under Admin > *Checking rules*.
- [ ] An email with a failed DMARC result, and one from an unknown domain, both stop for review.
- [ ] A Word file, an old `.xls`, a scan and a password-protected PDF each behave as the user guide says.
- [ ] The EICAR test file is refused.
- [ ] A load of three times the busiest hour clears within the target, on staging with the real AI and the SAP test system. SAP is the likely limit: the app makes one call at a time and about four for each order, so orders an hour ≈ 3600 ÷ (4 × seconds per SAP call). Enter the measured times in `tools/load_test.py` to estimate first.
- [ ] **Roll back** was run once in staging, and the app worked afterwards.
- [ ] A database restore was practised and timed (see runbooks).
- [ ] An alert reached the on-call person.
- [ ] An independent security test was done and its findings closed.
- [ ] Staff completed acceptance testing with the user guide.

## Go-live

1. **Shadow run**, at least two weeks. The system starts in this mode. Staff key orders as before; the app compares and reports.
2. **Pilot.** Admin: *Go live*, and move two or three customers to *Approval*. A person approves every order.
3. **Expand**, customer by customer.
4. **Automate** a customer only when the Admin screen shows that the gate is met. The admin who confirms records the business sign-off. Then switch on automatic booking.

One wrong order returns its customer to approval at once.

## Changes to the database

The new schema runs with the old version during a release, so only add. To remove or rename a column, release twice: first stop using it, then remove it.
