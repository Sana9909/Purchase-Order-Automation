# Purchase order automation

Reads purchase orders from a mailbox, checks them, simulates them in SAP and creates the sales order after approval.

## Run it on one computer

Needs Python 3.12 and Node 22. No Azure or SAP is needed: stand-ins and sample emails are used.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
npm --prefix web ci
npm --prefix web run build
.venv\Scripts\poauto dev
```

Open http://127.0.0.1:8000. Drop more `.eml` files into `.data/mailbox/inbox`; replies appear in `.data/mailbox/sent`. [The sample emails](docs/scenarios.md) cover every scenario of the use case brief.

**Use the real AI (TCS GenAI Lab)**

1. Copy `.env.example` to `.env`, and put your key after `PO_GENAILAB_API_KEY=`. Git ignores this file.
2. Check it. This sends one made-up order:

```powershell
.venv\Scripts\poauto check-ai
```

3. Restart `poauto dev`. Its first lines say which AI is used.

The text of emails and files then goes to GenAI Lab, so use sample or approved data only. Staging and production use Azure AI Foundry and refuse GenAI Lab. Remove the key to go back to the stand-in.

## Test it

```powershell
.venv\Scripts\python -m pytest -q -n 4
npm --prefix web run build
npm --prefix web run test:e2e
```

The second test run clicks through review, approval and admin in the browser that is already installed (Edge on Windows, Chrome elsewhere). It starts its own copy of the app in a temporary folder, so your `.data` is not touched. The build comes first because the tests use the built web app.

**Load test**

```powershell
.venv\Scripts\python tools/load_test.py --pos 300 --history 50000
.venv\Scripts\python tools/load_test.py --pos 40 --realistic
```

It sends many orders at once to every service, each in its own process, with a temporary database and stand-ins. It shows which step and which database statement is slow, and fails if an order is lost, booked twice or changed. `--realistic` adds assumed waiting times for the AI, the document reader and SAP; set your own with `--ai-seconds`, `--read-seconds` and `--sap-seconds`. It measures this app, not Azure or SAP: the real test is on staging.

## How it works

Eight services share one image. Each has its own queue; events carry IDs, never email content.

| Service | Does |
|---|---|
| mail | Fetches email, checks the sender (DMARC), stores it, sends replies |
| classification | Finds the type and language |
| attachment | Unpacks, scans for malware, reads files into text with positions |
| po_processing | Extracts fields with the LLM, then checks them with ordinary code |
| sap_adapter | Simulates, searches, creates, and finds out what happened after a timeout |
| inquiry | Answers status questions |
| workflow | Decides who must look, approvals, automatic booking |
| reporting | Reports, alerts, retention |

The API (`src/poauto/api`) is the only way in for the web app (`web/`).

**Rules that must stay true**

- The LLM only reads. It has no tools, and every value must appear in the source text.
- A create is sent to SAP once per approval. After a timeout the app searches SAP; it never sends again by itself.
- The database refuses a second active PO with the same customer and PO number.
- Logs hold IDs and codes, never content, addresses or prices.
- `audit_log` can only be added to.
- Staging and production refuse to start with a local stand-in.

## Documents

- [Deployment and go-live](docs/deployment.md)
- [Runbooks](docs/runbooks.md)
- [User guide](docs/user-guide.md)
