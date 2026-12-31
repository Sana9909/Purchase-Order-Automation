# User guide

## Your tasks

Open **Tasks**. The oldest is first.

| Task | What to do |
|---|---|
| Review | The app is unsure. Check the points listed at the top |
| Approval | Every check passed. An approver compares and creates the order |
| Email | A change, a cancellation or a question that a person must answer |
| Spot check | An order that was booked automatically. Confirm that it is right |

## Review a PO

1. Click a field. The original highlights where the value was read.
2. Doubtful fields come first, with the reason. Correct the value, or press *Confirm as read*.
3. Press **Save and simulate**. SAP checks price, stock and credit. Nothing is booked.
4. An approver presses **Create in SAP** and confirms.

If a colleague has the PO open, you see their name and cannot edit it.

## Red warnings: stop

*Sender not verified*, *unknown sender* and *new ship-to address* are how order fraud starts. Call the customer on a number that you **already have**. Never use a phone number or address from the email. Only an approver can accept these warnings, and must write the reason.

## Common reasons

| Reason | Meaning |
|---|---|
| Already in SAP | Someone keyed this PO, or it was sent twice |
| Ambiguous date or number | 03/04 or 1.250 can mean two things. Enter the right one |
| Price differs from SAP | Check the price list or the customer's agreement |
| File cannot be processed | Damaged, locked with a password, too large, or infected. Ask for a new file |
| SAP did not confirm | Look in SAP for the PO number before you approve again |

## Other actions

- **Reject** when it should not be booked. **Cancelled by customer** when they withdrew it. Neither can be undone.
- **Report a wrong order** at once if a booked order is wrong. Automatic booking stops for that customer. Correct the order in SAP yourself.
- **Mailbox** shows every email. Its *Status tracker* shows how far it got. If the type is wrong, choose another and press *Process again*. The same button runs an email again with the same type. **Reply** answers the customer from the app and closes the task.
- Emails in other languages are translated automatically; **Translate to English** asks again if that failed. The translation is for reading only. Values are always taken from the original.

## Shadow run

A yellow notice on the dashboard says so. Key every order yourself, as before, with the customer's PO number as the reference.

## Write a new email
Open **Mailbox** and choose **New email…**. It goes to one address, from the shared mailbox. **Mailbox > Sent** lists everything the app and its users sent. Nothing is sent during a shadow run.

## Read the reports
- **Booked with no human touch**: share of booked orders that were booked automatically and never needed review.
- **Fields read correctly**: share of fields in booked orders that nobody had to change.
- **Emails by result**: each email counts once. *Processed* is everything that is no longer being worked on by the app.
- **SAP, without an answer**: SAP did not reply in time. The app then looks in SAP before anything is sent again.

## Orders in a photo or scan
On one computer with a GenAI Lab key, the AI writes down the text of an image or scanned page. These orders are never booked automatically. Compare every value with the image before you approve: the page cannot mark where a value was found. At most 10 scanned pages per file are read.
