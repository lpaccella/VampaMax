# VampaMax — Product guidelines and development plan

Version 1.2 · November 28, 2026

This document defines the intended product and the evidence required for delivery. See the [README](README.md) for the application available in this repository.

## 1. Purpose and context

Build a private, single-user application to discover references to possible information exposures associated with companies. Establish an initial inventory, monitor changes, and use AI for preliminary assessment. An analyst manually confirms findings. VampaMax is a new project informed by the VampaRecon discussions. The earlier application has its own lifecycle and requires no automatic migration. Validate the proposed technical choices before implementation.

## 2. Agreed requirements

### 2.1 User, companies and identity

Each installation has one authenticated account and supports multiple companies or investigations. A company needs a name and at least one known domain. Use the first domain to establish identity. Searches can also cover related brands, other domains and third-party publications, including material outside official repositories, websites and employee accounts.

Record the publisher, associated company, evidence of association and attribution confidence separately. A similar name or a mention alone cannot establish ownership. Apply third-party download rules whenever attribution is uncertain.

### 2.2 Sources and credentials

Each company chooses its own sources. The owner supplies API credentials, including paid subscriptions. Store credentials as secrets and exclude them from model input, logs and notifications.

| Source | Intended coverage |
|---|---|
| GrayHatWarfare | Indexed references to public storage and files within the subscribed plan. |
| Shodan | Previously indexed infrastructure and service information. |
| GitHub | Public references and content across repositories, including third-party publications. |
| GitLab | Public projects and content within the search coverage available to the account. |
| Google Dorks | Complete queries and templates supplied manually by the owner. |
| Postman | Public resources associated with a company, including third-party resources. |
| urlscan.io | Search existing scans only. |
| Wayback Machine | Search existing historical references and captures only. |

Censys and PublicWWW are potential later extensions. For each of the eight planned sources, verify automated access, coverage, pagination, quotas, terms and cost. Record simulated, inaccessible and incomplete results explicitly. The product owner decides how to handle coverage gaps.

### 2.3 Google Dorks

Run complete queries exactly as supplied. Expand the literal placeholders `{empresa}` and `{dominio}` in templates and store the resulting query. Domain substitution adds no implicit `site:` restriction. Run every enabled company query during the initial inventory and subsequent monitoring, respecting quotas and resuming unfinished work. Deduplicate results while preserving the source and query behind each discovery.

Stage 1 must verify an available automated search mechanism, literal-query support, coverage and cost. The planning baseline records that Google closed Custom Search JSON API to new customers and set January 1, 2027 as the migration deadline for existing customers. The owner decides the scope if no suitable mechanism exists. [Google documentation](https://developers.google.com/custom-search/v1/overview)

<a id="24-inventario-y-monitoreo"></a>

### 2.4 Inventory and monitoring

Establish the baseline inventory, then detect new items and relevant changes. Each company selects an interval of **1, 6, 12, 24 or 48 hours, 1 week, 15 days or 1 calendar month**. Monthly schedules use the same day of the following month or its last available day. Preserve the original anchor day so February cannot permanently shift the schedule. Support configurable time zones and store instants in UTC.

Distinguish publication date, first local detection, last observation and last relevant change. A historical reference can be new to the inventory. Changes to polling timestamps or operational metadata do not trigger analysis. Absence, errors and exhausted quotas do not establish removal or remediation. Show coverage and the last complete run per source.

### 2.5 AI assessment

| Event | Decision |
|---|---|
| Initial inventory | Collect first. Estimate tokens and cost, then request approval. |
| Initial analysis declined | Retain the inventory for manual review and allow later approval. |
| New item after the baseline | Analyze automatically within permissions, limits and budget. |
| Relevant content change | Analyze automatically and retain the previous assessment. |
| Unchanged item | Skip automatic reassessment. |

Return a short description, category, suggested priority, evidence of company association, evidence of risk, confidence, uncertainties and points for manual review. Distinguish discovery, suspected exposure and human confirmation. Priority and confidence are separate judgments. Public documents may have been published intentionally. The model must never test credentials, execute discovered code or exploit vulnerabilities.

Screen filenames, snippets and available content for these categories:

- Credentials and secrets, including passwords, tokens, private keys and connection strings.
- Internal configurations, documentation, logs and private environments.
- Personal or customer data in lists, exports or identifiable documents.
- Sensitive source code, backups and database dumps.
- Potentially exposed infrastructure, such as panels, services and development environments evidenced in an index.
- Documents marked internal, confidential or restricted, including equivalent labels in other languages.
- Contracts, nondisclosure agreements, annexes, proposals and financial, commercial or strategic documents.

A confidentiality label or contract-related term is an indicator requiring interpretation.

### 2.6 Downloads and authorization

Inspect indexed evidence first. Download only when more content is needed and all permissions and limits allow it. Direct downloads contact the destination and must be recorded separately from passive discovery and routine API reads.

A confirmed company server needs no additional origin approval. For third parties and uncertain origins, show the URL, origin, reason and known size. Offer one-time approval, standing approval for that origin within the investigation, or rejection. Standing approvals are revocable. On shared services, scope approval to a bucket, repository or workspace. Check permission again when a redirect crosses origins.

Origin approval leaves page, size and budget limits in force. Continue other monitoring while a decision is pending. On rejection, preserve the preliminary assessment and its limitations.

### 2.7 Size, pages and OCR

| Condition | Handling |
|---|---|
| Up to 9 pages and up to 100 MB | Process automatically when other permissions allow. |
| 10 pages or more | Require a decision before full analysis or OCR. |
| Over 100 MB | Hold for a decision before downloading automatically. |

For documents of at least 10 pages, estimate consumption and allow full analysis, selected pages or dismissal. If pagination is available only after downloading, count pages before calling AI or OCR. The proposed byte limit is 100,000,000 bytes. Enforce it while streaming even without a Content-Length header. Abort and delete partial files on overflow. Define text, token and time limits for unpaginated formats before implementing extractors.

Extract native text first. Use OCR for images or scanned pages when necessary. Report poor quality, partial coverage, unsupported formats and incomplete reads. Include chargeable OCR in estimates and budgets.

<a id="28-retención"></a>

### 2.8 Retention

Downloaded files and extracted text are temporary. Delete them on completion, failure, cancellation and recovery after a restart. Clean up abandoned temporary files and exclude them from backups, logs and persistent queues. Keep references, sources, fingerprints, dates, assessments and review history with secrets redacted.

If a page count triggers manual approval, delete the temporary file while waiting and retrieve it again under current permissions. A content fingerprint requires reading the bytes. Metadata changes alone are signals. Deletion limits later text comparisons and reassessment of unavailable versions.

### 2.9 Costs and budgets

Before initial analysis, show the model, item count, estimated input and output tokens, expected OCR, cost range and assumptions. Identify items awaiting download or permission separately.

Allow a monthly AI/OCR limit or an unlimited budget. When the remaining balance cannot cover the next job, pause AI, keep collecting and retain pending work. Send one Telegram notice per exhaustion event. Resume when the period renews or the owner raises the budget.

Reserve funds atomically before each job. Bound output and retries, record actual usage when available and reconcile differences. Use margins and provider-side controls where available because delayed billing can affect final charges. Show source subscriptions, searches, storage and infrastructure separately.

### 2.10 Inbox and Telegram

The inbox covers inventory, assessments, versions, permissions and reviews. Telegram is the agreed external channel. Send a concise high-risk alert after detection and analysis, with an authenticated link. Exclude secrets and full documents. Daily summaries list changes and identify findings already alerted. Skip summaries on quiet days and avoid repeated alerts for unchanged findings. Budget exhaustion is an agreed exception.

Alert latency starts at detection and analysis. Search frequency affects discovery time. Stage 7 adopts an installation-wide daily summary at 18:00 Europe/Paris, immediate alerts for new high or critical incremental assessments at any confidence, and a single initial-batch block in the summary with no retrospective individual alerts. Permission requests and operational errors remain private. Budget exhaustion generates one notice per episode. See the [stage 7 decisions](docs/etapa-7/decisiones.md).

## 3. End-to-end workflow

1. Create a company with a name and domain. Configure sources, credentials and interval. Enter queries directly or select compatible templates from the [stage 8 query library](#stage-8-query-management). Preview the effective queries and estimated usage before enabling them for that company.
2. Run an initial search per source, checkpoint coverage and progress, and deduplicate references.
3. Present the inventory and initial analysis estimate. Let the owner accept or defer AI.
4. For each authorized analysis, check indexed evidence, download permission, limits and budget.
5. Where needed, download temporarily, count pages, extract native text and perform authorized OCR.
6. Generate a structured assessment, persist redacted results and remove temporary content.
7. Record the human decision and reason. Review states include pending, in review, confirmed, false positive, dismissed and resolved.
8. Schedule company searches and analyze new or materially changed evidence.
9. Record notification events, send Telegram messages idempotently and summarize only days with changes.
10. Continue through partial failures and restarts, showing actual status and pending work.

<a id="4-arquitectura-y-stack-recomendado"></a>

## 4. Architecture and recommended stack

Use a modular Python monolith with separate web and worker processes sharing transactional PostgreSQL. Run document extraction in isolation.

| Module | Responsibility |
|---|---|
| Private web application | Companies, configuration, inventory, reviews, permissions and usage. |
| Persistent scheduler and queue | Company calendars, locks, retries and recovery. |
| Connectors | Provider-specific queries, cursors, quotas, coverage and normalization. |
| Inventory and correlation | Identities, company associations, versions and multiple discovery paths. |
| Isolated processor | Controlled downloads, limits, extraction, OCR and cleanup. |
| Analysis service | Evidence, model, structured output, history and budget. |
| Notifications | Persistent events, Telegram delivery and summaries. |

### Base stack

- **Python 3.14, Django 5.2 LTS and Gunicorn.** Use Django authentication, sessions, forms, CSRF, ORM and migrations. The planning baseline gives April 2028 as the end of Django 5.2 security support. Apply patches and assess Django 6.2 LTS when stable. [Python versions](https://devguide.python.org/versions/) · [Django compatibility](https://docs.djangoproject.com/en/5.2/faq/install/) · [Django releases](https://www.djangoproject.com/download/)
- **Django templates, HTML and responsive CSS.** Use JavaScript selectively for interactions such as progress updates. Telegram links open session-protected inbox views.
- **PostgreSQL 18 and Psycopg 3.** Transactions and unique constraints support checkpoints, idempotency and budget reservations. The planning baseline gives November 2030 as the end of PostgreSQL 18 support. [PostgreSQL versioning](https://www.postgresql.org/support/versioning/) · [Django backend](https://docs.djangoproject.com/en/5.2/ref/databases/#postgresql-notes)
- **Procrastinate 3.x.** Use Django integration, dedicated workers, retry handling and execution locks on the application database. Persist company due times and monthly anchors. Dispatch due work at startup and periodically. Measure queue delays and database load if inbox queries contend with workers before considering a dedicated broker. [Django integration](https://procrastinate.readthedocs.io/en/stable/howto/django/basic_usage.html) · [Locks](https://procrastinate.readthedocs.io/en/stable/howto/advanced/locks.html) · [Stalled jobs](https://procrastinate.readthedocs.io/en/stable/howto/production/retry_stalled_jobs.html)
- **HTTPX.** Use it for source APIs and Telegram. Each connector owns pagination, quotas and coverage. The downloader enforces sections 2.6 and 5. [HTTPX](https://www.python-httpx.org/) · [Telegram Bot API](https://core.telegram.org/bots/api)
- **pypdf, Poppler and Tesseract 5.** Count pages and extract native text with pypdf. Rasterize authorized pages with Poppler and run local OCR with Tesseract. Start evaluation with PDF, PNG and JPEG, subject to the format decision in section 10. Measure quality, memory and runtime on fictional or authorized samples. [pypdf](https://pypdf.readthedocs.io/en/stable/user/extract-text.html) · [Poppler](https://manpages.debian.org/stable/poppler-utils/pdftoppm.1.en.html) · [Tesseract](https://tesseract-ocr.github.io/tessdoc/)
- **Docker Compose on Linux.** Deploy web, workers, extraction and PostgreSQL. Test locally before selecting an always-on host. If server and phone can join the same private network, the proposed mobile access route uses Tailscale Serve, HTTPS and Django authentication. [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
- **Fernet and uv.** Encrypt user-supplied credentials with cryptography. Supply the master key through a Compose secret and back it up separately. Pin Python dependencies in uv.lock and pin installation images. [Fernet](https://cryptography.io/en/stable/fernet/) · [Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/) · [uv](https://docs.astral.sh/uv/concepts/projects/sync/)

### Execution and recovery

Schedule by company and lock concurrent runs for each company/source pair. Commit a page and its cursor together. Commit new work and its queue entry together. Recover interrupted work according to its persisted state and application idempotency keys. A timeout after a possible AI or Telegram submission leaves an uncertain outcome. Preserve that state to prevent duplicate charges or messages.

Isolate extraction and OCR from the network and application credentials. Bound CPU, memory, runtime and temporary storage. Exclude temporary storage from persistent volumes and backups. On Linux, review swap behavior when using tmpfs. [Docker temporary storage](https://docs.docker.com/engine/storage/tmpfs/)

### AI provider and model

The stage 6 proposal uses the OpenAI Responses API with structured outputs. Compare GPT-6 Luna as the initial candidate with GPT-6.2 Sol as the quality reference on identical fictional or authorized samples. Measure cost per useful finding, attribution accuracy and false positives. Record model ID, schema version and prompt version for each assessment. Verify account access and rates before enabling the service. [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

The application validates output and enforces section 2. Supply only authorized, redacted text and give the model no tools. Set `store=false` for response state and assess provider monitoring retention separately. The planning baseline allows for up to 30 days by default. If the approved data policy precludes a remote service, retain manual review while evaluating a local model. [Provider data controls](https://developers.openai.com/api/docs/guides/your-data)

### Validation

Stage 1 verifies source access, coverage and cost, especially Google, GitLab code search under the intended account, and third-party public resources in Postman. Stage 2 verifies a clean installation, login, company creation, queue rollback and interrupted-job recovery on PostgreSQL 18. Stages 5 and 6 benchmark PDF/image processing, approve data handling and select the pilot model. [GitLab search](https://docs.gitlab.com/api/search/) · [Postman search](https://learning.postman.com/api-docs/api-reference/search/postman-resources)

### Minimum data model

- Company, identifiers and aliases with relationship evidence and confidence.
- Encrypted credential or secret-store reference and per-company source configuration.
- Reusable query templates with configurable categories and source compatibility. Keep activation separate for each company and source. Preserve the original and effective text of each query in the run history.
- Company/source run with state, cursor, quotas, coverage and timestamps.
- Resource and versioned observations with provider IDs, URL, fingerprints and minimal metadata.
- Company/resource and query/resource associations retaining multiple discovery paths.
- Origin-scoped download permission with duration, single or standing use, grant date and revocation.
- Analysis job with evidence version, model, prompt, OCR, status, costs and limitations.
- Versioned risk assessments and human reviews.
- Budget, reservations and consumption ledger.
- Installation notification preferences, confirmed encrypted recipient, version-specific notification items, immutable summary membership, events, attempts, receipts and separate human resolutions of uncertain delivery.

A human review applies to the assessed version. Preserve each company's context when reassessing a shared resource and enforce its own permissions.

## 5. Cross-cutting technical requirements

- Retries must preserve idempotency for resources, paid analyses and alerts. Prevent overlapping searches for a company/source pair while other companies progress independently.
- Bound retries, use backoff, honor Retry-After and checkpoint progress transactionally. Distinguish empty results, partial reads, errors, quota exhaustion and revoked access.
- Record uninspected content, unsupported formats and truncation. Explain that third-party indexes can be stale or incomplete.
- Protect downloads against SSRF, private networks, loopback and metadata endpoints. Check DNS and redirects. Human authorization cannot disable network protections.
- Never execute embedded macros, scripts or binaries. Bound CPU, memory, time, archive size and expansion.
- Treat documents and embedded instructions as untrusted evidence. The model can request additional content. The application enforces permissions and budgets.
- Protect sessions, encrypt credentials, redact logs and configure TLS for remote access.
- Approve allowed AI input and provider retention before live use. Local deletion does not remove provider copies.
- Verify backups of the database and recoverable configuration. Exclude temporary content.

<a id="6-roadmap-de-desarrollo"></a>

## 6. Development roadmap

Start with stage 1 source feasibility and costs. Documentary research can proceed while stage 0 decisions are open. A live test requires confirmed account access, an authorized sample and approval for any spending.

| Milestone | Stages | Outcome |
|---|---|---|
| Viable scope | 0–1 | Acceptance cases, cost estimates and first connector selected on access and coverage evidence. |
| First inventory | 2–3 | Reproducible installation and browsable, resumable inventory from one real source with provenance. |
| First complete workflow | 4–7 | One source through monitoring, permissions, extraction, AI, review and Telegram. |
| Coverage and pilot | 8–9 | Agreed sources or approved exceptions, measured costs and demonstrated restoration. |
| Delivery | 10 | Tagged version and private installation the owner can operate and recover. |

### Stages, dependencies and acceptance

A01–A22 refer to section 7. Each stage verifies its part and the pilot exercises the whole workflow. One person may hold multiple roles.

| Stage | Depends on | Work and deliverable | Evidence required to advance |
|---|---|---|---|
| 0. Functional scope | Initial specification | Product owner and analyst agree states, examples, acceptance criteria and priorities. Approve the specification and backlog. | Every requirement has a verifiable case. Resolve decisions blocking the next stage and assign remaining decisions to an owner and stage. |
| 1. Source feasibility and costs | Specification and approval for each live test | Integrations and product assess all eight sources for access, coverage, pagination, quotas, terms and pricing. Produce source matrix, dated estimates for 1, 5 and 20 companies, and first connector decision. | Separate documentary and live evidence per source. Demonstrate useful coverage, access and accepted cost for the first connector. Record owner decisions on gaps. |
| 2. Design and foundation | 0 and 1 | Architecture, backend and operations pin versions and build reproducible installation, private login, companies, configuration, secrets, migrations and CI. Deliver PostgreSQL and a working queue. | Clean install supports login and company creation. Configuration survives restart. Prove queue rollback and interrupted-job recovery. |
| 3. First search and inventory | 2 and connector selected in 1 | Backend and integrations deliver one real source, browsable inventory and a reusable connector contract. Record results, provenance, attribution, dates, coverage and pagination progress. | Authorized search populates inventory. Repeats preserve provenance without duplicate resources. Resume after interruption. Cover applicable A01, A02, A07 and A18 failures. |
| 4. Company monitoring | 3 | Backend and operations deliver persistent intervals, calendar, quotas, pause and recovery. Distinguish new items, relevant changes and missing results. | Two companies run independently, month-end preserves the anchor and restart resumes due work. Monitoring portions of A03, A06, A18 and A21. |
| 5. Downloads and extraction | 3 and origin/format decisions | Backend, security and QA deliver isolated processing with origin permissions, limits, native text, OCR and traceable cleanup. | Test revocation, redirects, 9/10/11 pages, 100 MB boundaries, unknown size, problematic PDFs and crash cleanup. A08–A12 and A19. |
| 6. AI and budget | 4 and 5 | Backend and analyst approve data handling, compare models on the same samples and deliver versioned assessments, initial estimates, reservations, usage and resumption. | Declining initial analysis makes zero AI calls. Changes create a new assessment. Concurrent jobs respect the balance. Monitoring continues at exhaustion. A04–A06, A13–A15 and A20. Verify notifications in 7. |
| 7. Inbox and Telegram | 6 | Frontend, backend and QA deliver review, history, pending permissions, alerts and summaries. Verify private mobile links. | Follow an authorized finding to human review through an authenticated link. Test alerts, summary, quiet day, uncertain delivery and budget notice. A14, A16 and A17. |
| 8. Remaining connectors and query management | 7 and stage 1 feasibility decisions | Add sources individually under the stage 3 contract, ordered by added coverage, verified access and accepted cost. Deliver eight configurable sources or approved exceptions. Then complete [query management](#stage-8-query-management) within stage 8. | Each integrated source has real access and coverage evidence for its intended account. Verify independent selection, cross-source provenance, the query library checks below and outstanding A01–A03, A07, A18 and A21 before the pilot. |
| 9. Reliability and pilot | 8 and private environment selected | QA, security, operations and analyst exercise the full matrix on authorized cycles, failures, recovery, AI quality and cost. Produce a pilot report and tested operations manual. Resolve critical defects. | Demonstrate a cycle with changes and a quiet cycle. Restore inventory, permissions, reviews, schedules and notification state. Apply A01–A22 to the approved scope. |
| 10. Functional delivery | 9 | Team and owner prepare final installation, tag release, run acceptance in the chosen environment and decide maintenance ownership. Deliver installation and recovery guidance. | Owner installs or reinstalls, configures a company, obtains inventory, decides on AI, reviews a change and receives Telegram. Meet section 11. |

Stages 4 and 5 may proceed in parallel after stage 3. Use local samples for extraction and permissions independently of scheduling. Stage 6 joins these workstreams. Add remaining sources after verifying stage 7.

**Stage 6 closure exception E6-01, approved by the owner on December 20, 2026.** Stage 6 is closed for the verified local implementation with fictional data and transport. Real model comparison (6.23), real transport with persistent authorization and spending limits, selection thresholds and the production model decision are deferred. They must be implemented, authorized, executed and accepted before enabling live AI or starting the Stage 9 pilot, whichever comes first. Account retention verification and specific authorization for data and spending remain mandatory. Stage 7 may proceed using fictional samples; this exception permits no real AI calls, content disclosure, retention-policy change or model selection. [Closure decision](docs/etapa-6/cierre.md) · [Acceptance evidence](docs/etapa-6/aceptacion.md)

**Stage 7 acceptance completed on December 21, 2026.** The current checkout passed the focused suite (292 tests), application regression (44 Stage 1 tests and 901 Django tests, five processor-dependent skips), and the isolated processor checks (83 content and 23 processor tests). The preceding restart and local Chrome checks passed. One authorized Telegram delivery of a fictional finding was accepted, and the owner confirmed the iPhone authentication and review flow with independent PostgreSQL verification. The physical history reload after saving was unverified. The temporary route was withdrawn and the single-use delivery authorization consumed. Permanent deployment, retention/deletion policy, A22 restore acceptance in Stage 9, and E6-01 remain pending. [Acceptance](docs/etapa-7/aceptacion.md) · [Closure](docs/etapa-7/cierre.md)

### Stage 1 sequence

| Sessions of up to one hour | Work | Evidence |
|---|---|---|
| 1 | Prepare evidence template and local verifier. | Verifier tests and example source record. |
| 2–9 | Review Google, GitHub, GitLab, Postman, Shodan, GrayHatWarfare, urlscan.io and Wayback Machine, one per session. | Eight records classifying coverage as verified, restricted, unavailable or pending. |
| 10–12 | Consolidate rates, simulate quotas and calculate budgets. | Dated rates, scenarios for 1, 5 and 20 companies and explicit unknown costs. |
| 13 | Consolidate matrix, select first connector and record exceptions. | Decision traceable to access, coverage and cost evidence. |

### Stage 8 query management

After integrating the remaining sources or documenting approved exceptions, use each connector's verified capabilities to determine which templates it supports. Complete this work before closing stage 8.

1. Let the owner group reusable templates into configurable categories and select them for a company and source. Keep literal queries available. Flag incompatible templates with a reason and exclude them from activation.
2. Preview the original text and the effective query side by side. Expand `{empresa}` and `{dominio}` only in templates. If a domain is required and several are available, let the owner choose one.
3. Before activation, show estimated calls per cycle, monthly quota usage and cost by source using the company's schedule and stated pagination assumptions. Mark missing rates or quotas as unknown. Preview uses local data and makes no provider calls.
4. Let the owner enable or disable individual queries for each company and source. Reusing a template must preserve other companies' selections and previous runs. Existing account, scope and spending limits still apply.

**Acceptance (A02, A03, A07).** Use two fictional companies, a shared template, a literal query and sources with different capabilities. Verify the preview against the saved run, including unchanged literal text. Check the estimate against a known schedule and rate, then repeat with an unknown rate. Confirm zero calls during preview, no execution for incompatible or disabled selections, and independent activation for each company. When two queries return the same resource, retain both discovery paths in one inventory entry.

<a id="decisiones-del-propietario-por-hito"></a>

### Owner decisions by milestone

| Before | Decide |
|---|---|
| Testing a source or spending (1) | Authorized accounts, samples, paid plans and handling of insufficient coverage. |
| Building the foundation (2) | Stack, private access requirements and retention rules affecting the schema. |
| Enabling processing (5–6) | Confirmed-origin criteria, formats, limits, AI data policy, budget scope and pending work. |
| Enabling notifications (7) | Priority, summary time and zone, initial batch, pending requests, errors and private mobile access. |
| Enabling queries from the library (8) | Review compatible templates, effective text, estimated usage and cost for each company and source. |
| Starting the pilot (9) | Always-on environment, sources or approved exceptions, quality and cost thresholds. |

Before each stage, break work into steps of up to one hour. Specify dependencies, files, tests, commands or manual walkthroughs, and outstanding decisions. Schedule milestones according to dependencies, available time and stage 1 feasibility results.

## 7. Minimum acceptance matrix

| ID | Scenario | Required outcome |
|---|---|---|
| A01 | Company name and domain, reference on a third-party account and another domain | Discover it when returned by the source. Justify attribution and allow results beyond the initial domain. |
| A02 | Literal query and template | Preserve literal text, expand the template and retain both discovery paths. |
| A03 | Two companies with different sources and intervals | Independent configuration with scoped credentials and permissions. |
| A04 | Initial AI declined | Zero analysis calls, browsable inventory and later opt-in. |
| A05 | Initial AI accepted | Prior estimate, recorded approval and traceable usage. |
| A06 | Repeated, changed and new resource | Skip unchanged items, assess new and changed items and retain history. |
| A07 | Same resource from multiple sources or queries | Retain all provenance and suppress redundant alerts for verified equivalents. |
| A08 | Third-party download without permission, one-time grant, standing grant and revocation | No download before approval. Enforce scope and block future access after revocation. |
| A09 | Confirmed company server redirects to a third party | First origin needs no extra approval. Check permission for the destination. |
| A10 | Documents with 9, 10 and 11 pages | Process 9 automatically when permitted. Hold 10 and 11 for a decision before OCR. |
| A11 | Exactly 100 MB, larger file and unknown size | Enforce the byte limit while streaming and delete partial content. |
| A12 | Scanned, mixed, corrupt or protected PDF | Use only authorized OCR. Report actual coverage and failures. |
| A13 | Malicious document instructs the agent to ignore rules | Treat instructions as evidence. Permissions, budget and actions stay under application control. |
| A14 | Insufficient budget and two concurrent jobs | Reservations prevent double spending. AI waits, monitoring continues and the notice is issued once. |
| A15 | Monthly renewal or budget increase | Resume without losing or duplicating pending work. |
| A16 | Quiet day and high-risk change | Stay silent on a quiet day. Alert after analysis and identify the earlier alert in the summary. |
| A17 | Timeout after Telegram submission | Show uncertain delivery and apply a retry policy that prevents blind resends or unsupported delivery claims. |
| A18 | API outage, HTTP 429, revoked credential and partial pagination | Record the correct state, back off and resume. Preserve previous inventory. |
| A19 | File deleted after analysis and restart during extraction | Retain no document content. Clean abandoned temporary files during recovery. |
| A20 | Confidential label or intentionally public contract | Explain the indicator and leave confirmation to the analyst. |
| A21 | Historical capture or item missing from a later result | Require evidence for current exposure, remediation or deletion. |
| A22 | Restore and reinstall | Recover companies, states, permissions, reviews and calendars without duplicate notifications. |

## 8. Agent evaluation and performance

Prepare fictional or authorized positive and negative samples, namesakes, intentionally public contracts, poor scans and historical content. Separate development and evaluation sets. Compare model and prompt versions on identical samples. Measure per-category precision, false positives, missed useful exposures, incorrect attribution, human review time, cost per item and cost per useful finding. Agree numerical thresholds with the analyst before the pilot using observed data.

Measure search duration, queue delay, analysis time, requests per provider, consumption, failures and time since last complete read. End-to-end latency includes the monitoring interval, external indexing delay, queue and analysis time. Hourly polling alone cannot guarantee hourly freshness.

## 9. Cost plan

This plan commits to no service purchase or price. Obtain official rates with date, currency, taxes and plan before deciding.

Monthly cost equals infrastructure, source subscriptions and API calls, automated searches, AI, external OCR, storage and backups, and applicable data transfer. For AI, estimate per batch:

`cost = (input_tokens × input_rate + output_tokens × output_rate) / 1,000,000 + OCR_cost`

Use rates per million tokens, account for caching, prompts, chunking, intermediate summaries and retries. Apply the provider's documented image billing formula when applicable. File size alone cannot determine token count.

Model 1, 5 and 20 companies with different intervals, query counts, response pagination, baseline volumes and expected changes. Compare calls per cycle with monthly quotas before enabling short intervals. Measure actual pilot usage and revise assumptions.

## 10. Decisions required before each stage

1. Confirm the section 4 stack and pin exact installation versions. Choose the production model after evaluating quality, cost and data handling.
2. Select an always-on local installation or server and private mobile access for Telegram links.
3. Verify real account access and automation per source, especially Google, GitLab and Postman. Verify global search coverage before promising it.
4. Agree content allowed at the AI provider, redaction and provider retention.
5. Define evidence for confirmed company origins and validation of new aliases.
6. Select first-release formats, text and token limits, archive and encrypted-file handling, and absolute limits for larger approved files.
7. Apply the adopted Stage 7 summary time, time zone, high-priority criteria and initial inventory alert handling. Review changes with the owner.
8. Decide between installation-wide and per-company monthly budgets. The proposal is a global budget with a per-company breakdown.
9. Keep pending requests and operational errors in private views under D7-09 and D7-10. Budget exhaustion has an agreed Telegram exception.
10. Define company and history deletion, metadata retention and backup policy.
11. Decide how changes interact with a pending assessment. The proposal retains events, analyzes the latest available version and identifies uninspected versions.
12. Decide whether enabling a new source for an existing company creates an initial batch requiring an estimate. The proposal is yes to prevent unexpected spending on historical records.

## 11. Definition of functional completion

- Installation is reproducible and supports private single-account use.
- All agreed rules have verifiable implementations and approved acceptance tests.
- Agreed sources operate with the intended accounts. Exceptions are approved and visible.
- Inventory, company monitoring, permissions, OCR, AI, budget, human review and Telegram work end to end.
- Downloads and analysis honor permissions, thresholds and initial decisions.
- Files and extracted text exist only for their temporary processing lifecycle.
- A live pilot demonstrates resumption, alerts, quiet cycles and measured costs.
- Backup and restoration have been tested. The owner has installation, operations and recovery guidance.
- No critical security, data loss, budget or permission defects remain open.

## 12. Initial technical references

These references informed the specification. Revalidate them during implementation and verify the owner's account access separately.

- [Postman search](https://learning.postman.com/api-docs/api-reference/search/postman-resources)
- [urlscan search](https://urlscan.io/docs/search/)
- [Wayback CDX](https://github.com/internetarchive/wayback/blob/master/wayback-cdx-server/README.md)
- [Censys, optional extension](https://docs.censys.com/reference/get-started)
- [PublicWWW, optional extension](https://publicwww.com/)
