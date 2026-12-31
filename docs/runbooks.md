# Runbooks

Every alert is named `ALERT <code>`. To follow one email through all services, search the logs by its correlation ID:

```kusto
AppTraces | where Properties.correlation_id == "<id>" | order by TimeGenerated asc
```

Targets to agree with the client: uptime __, longest acceptable data loss __, longest acceptable recovery time __. On call: __.

## Stop everything

Admin > *Return to shadow run*. No order is created and no reply is sent. Orders already sent to SAP are still followed up. To stop only booking without approval, switch off *Automatic booking*.

If the app cannot be opened, stop the `sap-adapter` web app in the Azure portal.

## Manual fallback

1. Tell the order desk to key orders from the mailbox. Email stays in the mailbox; the app never deletes it.
2. Use the customer's PO number as the reference in SAP. The app searches for it and will not book the order again.
3. When the app is back, it processes what arrived. Orders already keyed appear as *already in SAP*: close them.

## Alerts

**dead_letter, dead_letters_open** - A message failed six times. Admin > *Messages that could not be processed* names the service and error. Fix the cause, then *Retry*: finished steps are not repeated and no order is sent twice. If it cannot be fixed, handle the email by hand and *Dismiss*.

**DeadletteredMessages** - Service Bus itself gave up, usually because a service keeps crashing. Check that service's container log, then move the messages back with Service Bus Explorer.

**sap_unavailable, sap_error_rate** - Email is still accepted and waits. Ask the SAP team. A 401 or 403 usually means that the SAP password expired: update `sap-password` in Key Vault and restart `sap-adapter` and `inquiry`.

**dependency_unavailable** - Azure AI, Document Intelligence, storage or the database did not answer. Messages wait up to 6 hours, then become dead letters. Check Azure status and quotas.

**oldest_waiting, ActiveMessages** - A backlog. Check the queue lengths. Raise `PO_CONCURRENCY` or the number of instances, but never for `sap-adapter`, `mail` or `reporting`.

**job_failed** - A timed job failed; the log names it. `poll_when_due` means that **no new email is being read**: check the identity's mailbox rights and Microsoft 365 status. Nothing is lost, because reading continues where it stopped.

**mailbox_subscription** - Microsoft Graph notifications could not be renewed. Email still arrives by polling, each minute. Check the identity's mailbox rights.

**document_failed** - One file could not be processed. A task is open for a person. Many at once suggest a problem with Document Intelligence.

**wrong_order** - Someone reported a wrong order. Its customer is back on approval. Correct the order in SAP, compare the PO's history with the document, and add the case to the accuracy test set.

**daily_ai_cost** - Spending passed the limit. Look for a mail loop or an unusually large document. The limit is under Admin > *Checking rules and alert limits*.

**silent, health, up** - A service is down. Look at its container log. If a release just happened, roll back.

## An order in *Checking SAP*

SAP did not confirm a create. The app searches for 5 minutes, then opens a task. Look in SAP for the customer's PO number **before** you approve again.

## Roll back a release

Run the **Roll back** workflow. The previous version is still in the staging slots. The database is not changed back; schema changes always suit the previous version.

## Restore the database

Practise this every six months and write the time here: __

1. *Return to shadow run*, then stop all web apps except `api`.
2. Azure portal > PostgreSQL server > *Restore*, to a **new** server, at a time just before the damage.
3. Create the private endpoint, then set the migration identity as Entra administrator.
4. Point `PO_DATABASE_URL` at the new server and run the migration job, which also restores the service role.
5. Start `mail` first. The saved mailbox position may be old; emails read again are recognised and skipped.
6. **Orders created in SAP after the restore point are missing here.** The app searches SAP before each create, so it will not book them twice. Compare the day's SAP orders with the app before you go live again.

## Test a new prompt or model

Run `poauto evaluate` on the test set with the new version. Release it only if no customer or format got worse. The model never upgrades by itself.

## Access

Give and remove roles in Entra. Review them every quarter. Every action is in the audit trail with the person's name.

**email_unclear** - Microsoft 365 did not confirm an email that a person wrote with **New email**. Look in the shared mailbox's Sent Items. Send it again only if it is not there.
