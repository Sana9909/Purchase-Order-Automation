# The scenarios of the use case brief

`poauto dev` loads one sample email for each. Open **Mailbox** and search for `Scenario`. They belong to the sample customer Globex, which is on automatic booking.

| # | Scenario | What you see | Try it |
|---|---|---|---|
| 1 | PO with attachment | PO-S101 is *Booked*, with an SAP order number | Open the PO and click a field: the PDF shows where it was read |
| 2 | PO in the mail body only | PO-S102 is *Booked* | |
| 3 | Email not in English | German email with an Excel file; PO-S103 is *Booked* | The English text is under the email |
| 4 | Missing mandatory fields | PO-S104 *Needs review*: the currency is missing | Enter `EUR`, then **Save and simulate**. It is booked |
| 5 | Product availability enquiry | *Answered*: simulated in SAP, reply sent, no order | Read the reply in the email |
| 6 | PO status inquiry, found | An automatic reply names the status of two orders | |
| 7 | PO status inquiry, not found | A task: no order with this number | **Reply…** answers the customer and closes the task |
| 8 | Others | Type *Other*, stays in the mailbox | Change the type, then **Process again** |
| 9 | Step failure, SAP error | PO-S109 *Needs review*, with SAP's message | Change the item to `BOLT-10`, then **Save and simulate** |
| 10 | Any step, any time | *Status tracker* in every email | **Process again** in the email; **Save and simulate** in a PO |

Also there: the same PO sent twice (stopped), and two POs in one file.

## Different from the brief

- **Approval first.** Real customers start with approval by a person. Automatic booking is opened for each customer once accuracy is proven.
- **Process again** is refused while the email has an active PO, so that nothing is booked twice.
- **Translation** is made and stored as soon as the type is known. If it fails, the order goes on and a person can ask for it again. Values are always read from the original.
- **Files** are in Azure Blob Storage, not Amazon S3. **Azure Service Bus** is used in place of Kafka.

## Needs the real systems

On one computer, Word files need LibreOffice, and images and scans need a GenAI Lab key. With a [TCS GenAI Lab key](../README.md#run-it-on-one-computer) the real AI is used, and three more samples are loaded: PO-S114 is an order in plain sentences, PO-S115 a photo and PO-S116 a scanned PDF. The last two always wait for approval, even for a customer on automatic booking. Without a key, the AI stand-in reads labelled English or German orders only, and translates a few sample phrases.
