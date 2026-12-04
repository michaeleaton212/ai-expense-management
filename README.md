# Expense Desk

Expense Desk is a local Python and SQLite application for reviewing employee expenses. Claude Haiku reads the uploaded receipt. Python compares its findings against the claim and applies configurable expense rules. Finance makes the final decision by default. An optional demo mode automatically approves matching claims and sends exceptions to a reviewer.

On 30 synthetic receipts, Claude extracted 120/120 reference fields and matched 28/30 expected review recommendations. It missed one category-limit violation that the Python policy caught. [Evaluation and limitations](#evaluation-and-verification)

![Review desk with eight synthetic claims and their review signals](docs/review.png)

## Try it locally

From a fresh checkout with [uv](https://docs.astral.sh/uv/) installed, run this command in a terminal. It selects Python 3.13 and installs the pinned application dependencies.

```sh
git clone https://github.com/michaeleaton212/ai-expense-management.git
cd ai-expense-management
uv run --python 3.13 --with-requirements requirements.txt app.py
```

Choose a reviewer password of at least 12 characters at the hidden prompt. Open **http://127.0.0.1:8000**. Submit a synthetic claim using **demo@example.invalid**. Keep its reference, open **Review desk**, and sign in with the password you chose. Claims survive restarts in the ignored `data/claims.sqlite`. Restarting signs out reviewers.

For live receipt analysis, copy `.env.example` to `.env`, set `OPENROUTER_API_KEY` locally and restart. An empty key leaves claims available for manual inspection. For email, start the local SMTP receiver in a second terminal **before submitting your first claim**. It displays synthetic messages locally.

```sh
uv run --python 3.13 --with aiosmtpd==1.4.6 python -m aiosmtpd -n -l 127.0.0.1:1025
```

For a conventional Python installation, create and activate a Python 3.13 virtual environment, then run `python -m pip install -r requirements.txt` and `python app.py`. Configure an optional persistent reviewer password with `REVIEWER_PASSWORD`.

### Try a sample claim

Upload the synthetic receipt at `docs/sample-receipt.png` in your checkout. Use **Demo Employee**, **demo@example.invalid**, **North Rail**, **March 8, 2025**, **Travel** and **CHF 42.00**. Enter ?Train to Basel for the quarterly supplier review? as the business purpose. Open the claim in the review desk to compare the receipt with the submitted fields. With no model key, the reviewer can still inspect the receipt and record a decision. [Sample receipt](docs/sample-receipt.png)

### Authorize an employee email address

The submission form checks the address before contacting SMTP. With default settings, use `demo@example.invalid`. For a different mailbox, set both values in the ignored `.env` and restart the app. For example, a synthetic test team could use:

```dotenv
MAIL_DOMAIN=team.example
MAIL_ALLOWED_RECIPIENTS=avery@team.example,rowan@team.example
```

Use a single domain and explicitly list each approved address at that domain. Domain names ignore case. The part before `@` must match the configured mailbox exactly, including any plus tag. The form distinguishes an invalid address, a disallowed domain, an unlisted mailbox and a configuration with no usable mailbox. It does not publish the allowlist.

Keep the local SMTP receiver for routine testing. Authorizing an address allows submission; it does not enable external delivery. Real delivery also requires a configured SMTP relay and `ENABLE_EXTERNAL_MAIL=1`. Process environment variables take precedence over `.env`, so update any launch-time overrides before restarting. The application checks the stored submission address against the active policy before each notification, including automatic approvals and review-delay notices.

### Automatic approval for matching demo claims

Set `AUTO_APPROVE_MATCHED=1` in the standalone application's environment and restart to enable automatic decisions on new submissions. The default remains reviewer approval. The automatic policy requires a receipt, matching extracted merchant/date/amount/currency, a consistent assessment, and passing policy and duplicate checks. A clean claim receives an approval email. A missing receipt, discrepancy, rule flag or unavailable assessment leaves the claim pending for finance. The employee receives a one-time email explaining the review and possible delay, then the final decision email after review. Receipt evidence can still be inaccurate. Use automatic approval only with synthetic demo expenses. Switching modes does not process historical claims.

## Submit and review

1. Enter the employee name and authorized email, expense date, merchant, category, amount, currency and business purpose. Add notes if needed. Upload a single-page PDF, PNG or JPEG up to 3 MB. A missing receipt creates a policy flag. A corrupt file produces a validation error and can be replaced or omitted.
2. Submission returns a unique reference and current status. Replaying the same submission returns the existing reference. A fresh submission with matching expense details or identical rendered pixels creates a flagged claim for investigation.
3. Finance searches the register by employee, reference or merchant and filters by status or flag. The dashboard counts claims across statuses. Open a reference to see the uploaded evidence, model extraction, discrepancies, policy findings and event history. The register displays the latest 200 matching claims.
4. Enter an explanation and record a decision. The app commits the decision before attempting SMTP. The message includes the employee name, reference, amount, currency, decision, reviewer explanation and next step. The reviewer sees whether SMTP accepted the message or delivery is unconfirmed.

![Employee expense submission form](docs/submission.png)

## Architecture and authority

```mermaid
flowchart LR
    E[Employee browser] --> W[Flask / Waitress on loopback]
    W --> P[Validate fields and normalize receipt]
    P --> DB[(SQLite claim and audit history)]
    P --> R[Python policy checks]
    P --> A[OpenRouter / Claude Haiku]
    A --> V[Validate schema and compare fields]
    R --> DB
    V --> DB
    DB --> D[Authenticated review desk]
    DB --> X[Optional automatic policy]
    X -->|Matching claim| H[Record decision and explanation]
    X -->|Exception| D
    X -->|Review-delay notice| M[Allowlisted SMTP notification]
    D -->|Human decision| H
    H --> DB
    H --> M
    M --> DB
```

**Deterministic checks.** The server validates dates, required fields, recipient, supported currency and positive two-decimal amounts. Edit `policy.json` and restart to configure currencies, category caps, the overall cap and the mandatory-receipt flag. Caps apply numerically in each listed currency. There is no exchange-rate conversion. SQLite serializes duplicate checks and claim insertion. The same employee, merchant, date, amount and currency or a reused receipt digest raises a flag.

**Model boundary.** The original project used Haiku for short text classifications. The standalone application uses the same configured model, `anthropic/claude-haiku-5.5`, for bounded visual extraction and advisory review. On December 4, 2026, the OpenRouter catalog advertised text, image and file input plus structured outputs. We exercised Chat Completions with image input. Single-page PDFs are rasterized locally so Claude and the reviewer see the same pixels. The app requests a strict schema, validates it locally, and compares the returned merchant, date, currency and amount in Python. Missing or conflicting evidence stays visible even if the recommendation says “consistent.” [Model catalog](https://openrouter.ai/api/v1/models) · [PDF input options](https://openrouter.ai/docs/guides/overview/multimodal/pdfs)

**Model choice.** Haiku provided multimodal input and strict JSON at a low measured cost for this narrow task. A fixed model ID, bounded output and capped route prices make the experiment reproducible within a small budget. No comparative benchmark established that Haiku outperforms other models. The image, submitted transaction fields, purpose and policy go to OpenRouter and its inference provider. Name, email and optional notes are excluded from the structured prompt. Receipt pixels and purpose text can still contain identifiers. Use synthetic inputs only.

**Human authority.** The model has no tools, database credentials, SMTP access or decision endpoint. Its output is advisory in the default workflow. In automatic demo mode, Python applies the documented approval conditions and sends the appropriate notice. Prompt instructions treat receipt and claim content as untrusted. Schema validation constrains shape. It cannot establish that the extracted facts are correct or that a receipt is authentic. A timeout, missing key, invalid response or uncertain field leaves the human review path available.

![Claim detail showing a PDF rendered as pixels alongside a live Claude assessment](docs/evidence.png)

## Evaluation and verification

The previous four-case evaluation measured text classification. The receipt evaluation defines 30 expected recommendations and per-field reference values before inference. It includes clean claims, changed totals, dates, currencies and merchants, missing fields, category and global policy limits, ambiguous or personal purposes and an instruction embedded in receipt pixels. Fixtures use a common synthetic layout. The renderer receives the receipt reference values independently of changes applied to the submitted claim. [Frozen cases](evaluation_cases.tsv) · [Harness](evaluate_receipts.py) · [Per-case measurements](docs/evaluation.json)

| Live receipt evaluation, December 4, 2026 | Result |
| --- | --- |
| Recommendation agreement | 28/30 (93.3%) |
| Needs-review classification | 19 true positives, 9 true negatives, 1 false positive, 1 false negative |
| Extracted fields including expected missing values | 120/120 exact matches |
| Missing or discrepant fields from the Python comparison | 12 true positives, 0 false positives, 0 false negatives |
| Invalid responses | 0/30 |
| End-to-end model request latency | Mean 3.312 s, median 2.908 s, nearest-rank p95 7.409 s |
| Provider usage | 31,407 input tokens, 4,848 output tokens, USD 0.0055647 |

Claude flagged the expected-consistent manual-printing claim and recommended consistency for a USD 275 drill against a supplies limit of 250. The Python rule flags the latter regardless of the recommendation. The sample is small, author-labelled and legible. It provides no estimate of field accuracy on phone photos, multilingual receipts, ambiguous exchange rates or real-world fraud.

A real Chromium browser exercised matching and mismatched receipts, an excessive amount, missing evidence, a vague purpose, duplicate submission, a simulated provider timeout, both decisions, two recipients, embedded instructions and unauthorized reviewer access. Six additional live receipt calls cost USD 0.0012021. The standalone runs cost **USD 0.0067668** together. Rerunning the original four text cases matched 4/4 labels and added USD 0.0001607, bringing those live runs to **USD 0.0069275**. The local SMTP receiver accepted both decision messages. The review desk and receipt-detail screenshots show synthetic claims from that run with Camunda stopped. The submission screenshot shows the current recipient-policy guidance. Its separate legacy smoke test subsequently completed both decisions on a dedicated loopback engine.

The submission check repeated all 12 browser scenarios in both modes from a fresh clone using controlled model responses. A further automatic-mode run used six live Claude calls (USD 0.0011896) and captured nine local notifications. Total measured inference cost across these test runs was **USD 0.0081171**.

A subsequent, separately authorized external delivery check confirmed one approval message in the designated inbox. The application records SMTP relay acceptance. Routine regression runs use a local receiver, so they can verify message contents and envelope recipients without sending external email.

Eleven automated tests passed, including recipient-policy feedback, persisted state after restart, submission replay, terminal decision replay, failed SMTP, validation, login throttling and invalid provider output. Ruff and mypy passed over all ten Python source and test files. Bandit reported no findings in the runtime modules. A pip-audit scan of the resolved Python runtime and test dependency set returned no known advisories on the verification date. This scan does not cover native PDFium internals or the legacy Java distribution.

### Reproduce the checks

Run in an activated Python 3.13 virtual environment. The default browser suite uses controlled provider responses and a real local SMTP listener. The live options incur inference charges and require a configured key.

```sh
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m playwright install chromium --only-shell
python -m unittest discover -s tests -v
python browser_check.py
python browser_check.py --automatic
ruff check app.py analysis_service.py receipt_image.py worker.py browser_check.py evaluate_receipts.py evaluate_openrouter.py smoke.py tests
mypy --check-untyped-defs --ignore-missing-imports app.py analysis_service.py receipt_image.py worker.py browser_check.py evaluate_receipts.py evaluate_openrouter.py smoke.py tests
pip-audit --no-deps --disable-pip -r requirements.txt
```

To rerun the live receipt evaluation and browser checks, configure `OPENROUTER_API_KEY` first. The evaluator rewrites `docs/evaluation.json`. Add `--screenshots` to the browser command only when refreshing the published images.

```sh
python evaluate_receipts.py
python browser_check.py --live
```

## Security and operational limits

- The server binds to loopback, validates the Host header, uses signed HttpOnly SameSite sessions, verifies CSRF tokens and checks reviewer authorization for the queue, evidence and decisions. Login and claim creation have persistent per-IP hourly limits. The demo uses one shared reviewer credential. Employee identity is self-reported.
- Files are size-limited and decoded according to actual format. Pixel dimensions, page count and page size are bounded. Storage and previews contain a re-encoded PNG. Original files and embedded PDF objects are discarded. Native decoding runs inside the application process.
- Exact recipient and domain allowlists apply at submission and notification. A decision request cannot substitute a recipient. SMTP configuration supports authenticated TLS, including implicit TLS on port 465. Remote mail additionally requires `ENABLE_EXTERNAL_MAIL=1` in standalone mode. See `.env.example` for all mail settings.
- The conditional update from pending to a terminal decision allows at most one application send attempt. A process failure or ambiguous SMTP acknowledgement leaves delivery unconfirmed. Reconcile with relay logs before any manual contact. The claim history records submission, assessment availability, decision and delivery state. This local audit history is mutable by a database administrator.
- SQLite and synchronous, time-limited provider calls keep setup small. There is no job queue, automatic invoice settlement, employee identity verification, retention scheduler, encrypted database, automated mail recovery or tamper-evident audit. Receipt snapshots, backups and logs require local access controls. The policy checks and exact duplicate matching can miss near-duplicates.
- A shared production deployment needs employee SSO, named reviewer roles, separation of duties, HTTPS and secure cookies, network isolation, secret rotation, retention/deletion controls, encrypted backups and restore tests. Isolate file processing with resource limits, review provider data handling, load-test persistence, implement a durable delivery outbox with reconciliation, and monitor cost, latency, failures and model quality on representative consented data. Keep the local demo off the public internet.

## Optional Camunda workflow and attribution

An audit of the starting revision 082ad35 found four employee fields, a deterministic CHF threshold, an optional three-label classifier, human review and dynamic allowlisted SMTP. The forms required Tasklist. There was no standalone server, uploaded receipt, document extraction or decision rationale in the message. Test scripts could run independently of the engine. The main portfolio gap was the lack of a verifiable connection between a document, an AI finding and a human decision.

Camunda is a process engine that persists tasks and controls who works on them. The earlier BPMN version is preserved as a separate legacy application. It has its own German Tasklist forms, purpose classifier and SMTP worker. Its REST worker does not share the standalone SQLite database. Camunda supplies graphical orchestration and task assignment at the cost of running Java, deploying forms and configuring engine permissions. SQLite fits this single-step local approval workflow. [Legacy setup and audit](docs/legacy-camunda.md)

Michael Eaton and the original collaborator credited as **dthfan2007** developed the school capstone. The portfolio retains their workflow and records the scope of the adaptation and publication permissions. [Provenance](PROVENANCE.md)

