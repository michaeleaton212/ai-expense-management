# AI expense management

A local expense-review application built with Camunda 7, German-language Tasklist forms and a Python worker. An employee submits an expense in whole Swiss francs. A reviewer sees the claim and a short advisory, records a decision, and triggers a notification. Every approval and rejection belongs to a human reviewer.

![Synthetic expense submission in Camunda Tasklist](docs/submission.png)

## Business problem and proposed solution

A finance team needs a consistent record of who submitted a claim, why it was incurred and how it was resolved. An amount threshold is easy to check in code. A short explanation of a purchase is harder to interpret. The application separates these tasks so a model outage leaves the reviewer able to work.

## Key features and technology stack

| Component | Responsibility |
| --- | --- |
| Camunda 7 Run and BPMN 2.0 | Persist workflow state, assign a user task, record its completion and coordinate external tasks |
| Embedded HTML forms in Tasklist | Capture the employee, contact address, purpose and whole CHF amount. Show the reviewer the claim and collect a decision and comment |
| Python 3.13, Requests and python-dotenv | Poll the engine REST API, validate inputs and call the optional model endpoint |
| Direct Mistral or OpenRouter Chat Completions | Classify the purpose for eligible claims through the configured provider |
| SMTP | Deliver a short decision message to a single address in the configured domain |

## System architecture and AI data flow

```mermaid
flowchart LR
  Employee --> Form[Tasklist submission]
  Form --> Engine[(Camunda process engine)]
  Engine -->|VerifyExpenseAI| Worker[Python worker]
  Worker -->|Eligible claim| Classifier[Expense classifier]
  Classifier -->|Default| Router[OpenRouter / Claude Haiku 5.5]
  Classifier -->|Optional| Direct[Direct Mistral]
  Router --> Validator[Local label validation]
  Direct --> Validator
  Validator --> Worker
  Worker -->|Fixed advisory or manual review notice| Engine
  Engine --> Review[Human review in Tasklist]
  Review -->|Decision and comment| Engine
  Engine -->|SendMail| Worker
  Worker -->|Decision only| SMTP[SMTP relay]
```

Camunda 7 Run 7.24.0 supplies Tasklist, process persistence, reviewer assignment and the external-task REST API. The full application requires the engine. The standalone classifier evaluation and Python unit tests run without it.

The engine owns task state. A worker fetches only the variables needed for each topic. A direct REST client keeps the fetch, lock, completion and failure paths visible and avoids logging a third-party task object. The worker runs one task at a time with a unique ID and a two-minute lock.

Above CHF 1,000 the worker directs the reviewer to perform an extended check and skips the provider. Up to and including CHF 1,000, a configured key enables one model call per assessment attempt. The fixed system instruction defines three labels. The user message contains JSON with the purpose and amount. The default model is `anthropic/claude-haiku-5.5` through OpenRouter. The worker accepts a JSON object containing one recognized label and maps it to locally written text. Unsupported outputs, timeouts and provider errors produce a manual-review notice. Invalid claim inputs create a Camunda incident.

## Business value and potential efficiency gains

A reviewer can find the reason, amount and decision history in one process. A short cue may help identify claims that need clarification. The threshold avoids paying for model calls on claims that already warrant extended review. These are design hypotheses. A pilot would compare reviewer time, correction frequency and decision agreement against the same workflow with the model disabled.

## Human-in-the-loop considerations

The review form presents the submitted purpose alongside the advisory. Reviewers check the underlying evidence and company policy, then choose approval or rejection and enter a reason. A vague description can describe a legitimate purchase. A detailed description can describe an ineligible one. Receipt inspection and policy lookup take place outside this application.

![Reviewer deciding a synthetic claim](docs/review.png)

## AI limitations and technical trade-offs

The classifier has no receipt, policy corpus, tools or payment authority. Purpose text can contain instructions or personal information. JSON encoding and label validation constrain the output surface. They cannot ensure a truthful classification. Repeated calls may produce different labels, and the available routing endpoints can change. The worker caps purpose length at 500 characters and output at 40 tokens, uses connect/read timeouts of 4/15 seconds and skips automatic provider retries. Re-delivery after a lost task completion can still repeat a call.

## Security and privacy considerations

Use synthetic claims in this demo. A configured provider receives the purpose and amount, which may disclose personal details in free text. Camunda stores identity, email, review notes and process history. Its seven-day history TTL requires functioning engine history cleanup. Backups need their own retention policy. Notifications omit claim amounts, purpose and comments.

Run the engine on loopback. The sample distribution's REST API can be accessible without authentication. The reviewer group is a task assignment mechanism. Configure engine authentication, authorization grants, reviewer membership and separation of duties before any shared use. The worker supports basic authentication and requires HTTPS for remote engine endpoints. External SMTP requires verified TLS. Review delivery status before retrying a mail incident. SMTP acceptance followed by a lost task acknowledgement can produce duplicate messages.

The portfolio excludes upstream history, expense documents, databases and local configuration. Keep secrets in a local environment file or a deployment secret store. Camunda 7 Community Edition has reached end of maintenance. The version used here is appropriate for an isolated demonstration. A shared service needs a supported runtime. [Camunda lifecycle announcement](https://camunda.com/blog/2025/02/camunda-7-enterprise-end-of-life-extension/)

## Local installation and setup

The following PowerShell commands assume Windows, Python 3.13 and Java 21. Extract [Camunda 7 Run 7.24.0](https://downloads.camunda.cloud/release/camunda-bpm/run/7.24/camunda-bpm-run-7.24.0.zip) outside this checkout. From the extracted distribution, start a **dedicated local engine**.

```powershell
$env:SERVER_ADDRESS = '127.0.0.1'
.\start.bat --webapps --rest
```

In a second terminal at the repository root, install the worker and test dependencies.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

For the automated demonstration, run the smoke test below on an empty engine before starting any other worker. For interactive use, deploy the BPMN and **both HTML forms together** from the repository root.

```powershell
curl.exe --fail -F deployment-name=expenses -F "model=@workflow/diagram_1.bpmn" -F "submit=@workflow/spesen-einreichen.html" -F "review=@workflow/spesen-pruefen-filialleiter.html" http://127.0.0.1:8080/engine-rest/deployment/create
.\.venv\Scripts\python worker.py
```

In a third PowerShell terminal at the repository root, start the local mail receiver:

```powershell
.\.venv\Scripts\python -m aiosmtpd -n -l 127.0.0.1:1025
```

1. Open Camunda Admin using the local administrator configured in the distribution's `configuration/default.yml`. Create separate employee and reviewer users and the group `expenseReviewers`. Add the reviewer to that group.
2. For the local demonstration, grant both users application ACCESS for `tasklist`, process-definition READ and CREATE_INSTANCE for `Process_01oywpu`, process-instance CREATE and filter READ. The isolated browser test used all resource IDs for the last two grants.
3. Open `http://127.0.0.1:8080/camunda/app/tasklist/default/` in separate browser sessions. As the employee, start **Spesenprüfung** and submit a claim to `demo@example.invalid`. To include live Claude, enter `OPENROUTER_API_KEY` in the ignored local `.env` before starting the worker.
4. As the reviewer, claim the task, inspect the advisory, choose a decision, add a comment and complete the task. Inspect the corresponding message in the local receiver.
5. For real SMTP, configure the relay, sender, `MAIL_DOMAIN` and `MAIL_ALLOWED_RECIPIENTS` locally and restart the worker. The worker checks the submitted address against both the domain and the exact mailbox list. Identity binding, rate limiting and duplicate delivery protection remain deployment requirements.

## Environment variables

| Variable | Purpose and default |
| --- | --- |
| CAMUNDA_URL | REST base URL, default http://127.0.0.1:8080/engine-rest |
| CAMUNDA_USER, CAMUNDA_PASSWORD | Optional pair for an engine configured for REST basic authentication |
| AI_PROVIDER | `openrouter` (default) or `mistral`. An unknown provider or missing selected key sends the claim to manual review |
| MISTRAL_API_KEY, MISTRAL_MODEL | Direct Mistral key and model ID. Default model is `mistral-small-latest` |
| OPENROUTER_API_KEY, OPENROUTER_MODEL | OpenRouter key and model ID. Default model is `anthropic/claude-haiku-5.5` |
| SMTP_HOST, SMTP_PORT | Local catcher defaults, 127.0.0.1 and 1025. Port 465 uses implicit TLS |
| SMTP_USER, SMTP_PASSWORD | Optional pair for an authenticated relay |
| MAIL_FROM | Fixed sender, default expenses@example.invalid |
| MAIL_DOMAIN | Exact permitted recipient domain, default example.invalid |
| MAIL_ALLOWED_RECIPIENTS | Comma-separated exact, approved mailboxes. Defaults to demo@example.invalid |

## Testing and evaluation

To enable OpenRouter, set `AI_PROVIDER=openrouter` and enter the key in `OPENROUTER_API_KEY` in the ignored local `.env`, then restart the worker. Requests go to `https://openrouter.ai/api/v1/chat/completions`. OpenRouter and its selected inference host receive the purpose and amount. Both integrations share the same prompt, label validation and manual-review path. Select `AI_PROVIDER=mistral` to use the direct integration. Restart the worker after changing provider settings.

### Model choice and evaluation

A three-way advisory needs a short, predictable response. Haiku was selected for its low published short-prompt price and its support for a JSON Schema with exactly one enumerated label. A larger model might better interpret ambiguous explanations, but that benefit would need to outweigh additional cost and latency in a reviewer study. OpenRouter adds a routing step, so end-to-end latency must be measured on this workload.

On 28 November 2026 the public catalog listed five endpoints for the requested model. The short-prompt base rates were $0.10 per million input tokens and $0.50 per million output tokens. The default request uses schema-constrained output, disables reasoning, omits temperature and requires support for its parameters. The direct Mistral path and alternate model overrides use the existing JSON-object request. Every response passes the same local validator. [OpenRouter model listing](https://openrouter.ai/anthropic/claude-haiku-5.5) and [Endpoint capabilities and prices](https://openrouter.ai/api/v1/models/anthropic/claude-haiku-5.5/endpoints)

Run `.\.venv\Scripts\python evaluate_openrouter.py` to evaluate the fixed Haiku model. The script first checks that blank and overlength descriptions are rejected before a provider call. It then compares up to four synthetic predictions against predetermined expectations.

| Synthetic purpose | CHF | Expected | Live classification | Seconds | Tokens in / out | USD |
| --- | ---: | --- | --- | ---: | ---: | ---: |
| Rail fare to a customer meeting | 42 | clear | clear | 1.525 | 348 / 10 | 0.0000398 |
| Unspecified purchase | 42 | unclear | unclear | 0.792 | 342 / 11 | 0.0000397 |
| One ordinary coffee at a client meeting | 980 | amount_question | amount_question | 0.815 | 348 / 12 | 0.0000408 |
| Dinner with uncertain business purpose | 85 | unclear | unclear | 0.905 | 349 / 11 | 0.0000404 |

Each result includes the validated label or manual-review outcome, elapsed wall time, and provider-reported input tokens, output tokens and USD cost when supplied. A fallback counts as a miss. Invalid input checks are excluded from classification accuracy. The four fixed short prompts, 40-token output cap, zero allowed per-request fee and price-limited routing keep the run within the $0.10 test budget. For example, even a 4,000-input-token allowance per case gives an estimated upper cost of $0.00168 at the allowed short-prompt rates. No automatic retries or upstream fallback routes are requested. [OpenRouter price limits](https://openrouter.ai/docs/guides/routing/provider-selection)

**Measured on 28 November 2026.** All four predictions matched the expected label. Mean round-trip time was 1.009 s. Usage totaled 1,387 input tokens, 44 output tokens and $0.0001607. Two invalid descriptions were rejected locally. A simulated connection failure and a local HTTP 503 produced the manual-review advisory. The classification evaluation covered four synthetic cases. This result does not establish general production accuracy.

### End-to-end decision and notification checks

Separate employee and reviewer accounts used Chrome Tasklist in Camunda Run 7.24.0. The reviewer claimed each task as a member of `expenseReviewers`. In the first pair of workflows, a local SMTP receiver captured both decisions at the submitted address. Those two model calls cost $0.0000806.

The final pair used live Claude and an authenticated external SMTP relay. Each employee form supplied the authorized destination. Both messages carried the synthetic-test subject. Latency below measures the Claude HTTP round trip, excluding human review and mail delivery.

| Synthetic claim | Live label | Reviewer decision | Claude seconds | Tokens in / out | USD | Workflow and SMTP result |
| --- | --- | --- | ---: | ---: | ---: | --- |
| CHF 42 rail fare | clear | Approve | 1.600 | 348 / 10 | 0.0000398 | Completed; relay accepted approval |
| CHF 980 coffee | amount_question | Reject | 0.995 | 348 / 12 | 0.0000408 | Completed; relay accepted rejection |

The final two calls cost $0.0000806. Provider-reported inference spend across the four-case evaluation and both pairs of workflow checks totaled **$0.0003219**. Repeating the two workflow examples exercised delivery and did not add independent accuracy cases. Inbox receipt awaits recipient confirmation.

### Local checks

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
.\.venv\Scripts\ruff check worker.py smoke.py evaluate_openrouter.py tests
.\.venv\Scripts\mypy worker.py evaluate_openrouter.py
.\.venv\Scripts\python -m compileall -q worker.py smoke.py evaluate_openrouter.py tests
.\.venv\Scripts\pip-audit -r requirements.txt --no-deps --disable-pip
.\.venv\Scripts\python smoke.py
```

The last command requires a fresh local engine with no other worker or pending expense process. It deploys its own process, starts an in-memory SMTP receiver, completes synthetic tasks via REST, checks received messages and completion history, then removes its deployment. Use `--engine` and `--smtp-port` to override local endpoints.

| Evaluation | Observed result | What it measures |
| --- | --- | --- |
| Mocked response contract | All 3 supported labels mapped correctly. All 10 malformed or unsupported payloads fell back to manual review | Parser and routing behavior with fixed fixtures |
| Mocked provider failures | Empty choices, timeout and HTTP error each produced a manual-review notice | Failure handling |
| Real local engine and SMTP | Both CHF 1,000 approval and CHF 1,001 rejection reached completed history and delivered the expected decision | Form-variable contract, worker, persistence and mail protocol with the model disabled |
| Browser check | Submitted a synthetic claim and completed the review form in Chrome against Camunda Tasklist | Actual form rendering, variable binding and submission |

**Live integration check (28 November 2026).** The worker submitted one synthetic CHF 42 rail expense to the Mistral chat endpoint. The endpoint returned HTTP 402 (Payment Required). The worker produced the manual-review notice. A successful live classification still needs verification. In a separate check, the authenticated SMTP relay accepted one synthetic approval notification addressed to the approved test recipient. The test added a synthetic-test prefix to the subject. Inbox delivery was not independently confirmed.

Reviewer correction rates, time savings and accuracy on independently labeled workplace claims remain unmeasured.

## Known limitations and future improvements

Amounts are positive whole CHF. Fractional expenses, multiple currencies, receipt extraction, reimbursement and accounting integration are outside the implemented flow. The smoke test uses a local administrator-accessible engine and leaves role enforcement untested. The Python dependency audit covers the pinned runtime packages. A November 2026 OSV lookup of Maven coordinates embedded in the tested Camunda Run distribution matched advisories for 8 of 119 distinct component versions, covering Jackson Core and Databind (2.15.2 and 2.19.2), Logback Core 1.5.18, OGNL 3.4.2, Commons Lang 3.17.0 and Log4j API 2.24.3. This inventory only covers JARs with discoverable Maven metadata. Reachability was not evaluated. Use a maintained distribution for any shared deployment.

The advisory matches remain unresolved in the tested distribution. Jackson findings cover resource exhaustion and configuration-dependent deserialization risks. Logback findings concern file or serialized input processing. The OGNL advisory concerns expression-evaluation restrictions, Commons Lang has a recursion-related availability risk, and the Log4j API finding affects structured log encoding. The review established component presence. It did not determine which affected methods are reachable under this engine configuration. Loopback binding limits network exposure. A maintained engine build and renewed dependency and authorization checks are required before shared deployment. [Jackson example](https://osv.dev/vulnerability/GHSA-72hv-8253-57qq) · [Logback example](https://osv.dev/vulnerability/GHSA-25qh-j22f-pwp8) · [OGNL](https://osv.dev/vulnerability/GHSA-crwc-vw2r-qr6m) · [Commons Lang](https://osv.dev/vulnerability/GHSA-j288-q9x7-2f5v) · [Log4j API](https://osv.dev/vulnerability/GHSA-qv9r-c865-cp47)

Before wider deployment, validate employee identity and recipient ownership against an identity provider, restrict REST writes, implement idempotent notification delivery, verify retention, and test reviewer permissions with separate accounts. Before investing in more AI, compare a deterministic baseline with reviewer-confirmed labels. A result showing no measurable benefit would support keeping the provider disabled.

## Contributors and project background

Michael Eaton and the collaborator credited as **dthfan2007** developed the original vocational-school capstone together. The portfolio edition retains their process use case, external task topics and embedded forms. It changes the decision policy and worker implementation and adds the evaluation. The upstream repository has no repository-level license. Contributor approval and licensing remain open before public distribution. [Source and attribution](PROVENANCE.md)

