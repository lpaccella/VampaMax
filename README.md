# VampaMax

VampaMax is a self-hosted Django application for reviewing possible information exposures by company. It collects references from public indexes and records where each reference was found. A single owner manages companies, domains, monitoring schedules, sources, queries and credentials through a private web interface.

The [product guidelines and development plan](LINEAMIENTOS_Y_PLAN.md) describe the intended workflow, including the implemented review inbox and notification workflow.

## Requirements

Run the commands below from the project root. You need Docker Compose with the Linux container engine running, Bash and Python 3.

The [Dockerfile](Dockerfile) and [Compose configuration](compose.yaml) pin image tags and digests. The application uses Python 3.14.10, uv 0.13.10 and PostgreSQL 18.7. The [dependency lock](uv.lock) pins Django 5.2.19 LTS, Psycopg 3.3.9, Procrastinate 3.12.0, Gunicorn 27.0.1, HTTPX 0.29.0 and cryptography 50.0.2.

## Install and sign in

1. Choose a free port and create a secrets directory outside the checkout. The generator preserves existing secrets.

   ```sh
   export VAMPAMAX_SECRETS_DIR="$HOME/.config/vampamax/secrets"
   export VAMPAMAX_WEB_PORT=8000
   install -d -m 700 "$VAMPAMAX_SECRETS_DIR"

   python3 - <<'PY'
   from base64 import urlsafe_b64encode
   import os
   from pathlib import Path
   import secrets

   os.umask(0o077)
   directory = Path(os.environ["VAMPAMAX_SECRETS_DIR"])
   for name, value in {
       "django_secret_key": secrets.token_urlsafe(64),
       "postgres_password": secrets.token_urlsafe(64),
       "credentials_master_key": urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
   }.items():
       path = directory / name
       try:
           with path.open("x", encoding="utf-8") as secret_file:
               secret_file.write(value + "\n")
       except FileExistsError:
           continue
       path.chmod(0o444)
   PY
   ```

   For an isolated test installation, change the directory and port and export a unique `COMPOSE_PROJECT_NAME`. Directory permissions restrict access on the host while the containers can read the individual files. Keep the secrets for the lifetime of the installation. The database password must match the volume, and recovering encrypted credentials requires the original Fernet master key. [Installation and key backup guide](docs/etapa-2/instalacion-local.md)

2. Start PostgreSQL and check its version. If Docker has exhausted its network ranges, check existing routes and subnets before applying the override in the [network setup guide](docs/etapa-2/instalacion-local.md#rangos-de-red-agotados-en-docker).

   ```sh
   docker compose up -d --wait db &&
   docker compose exec -T db psql -X -U vampamax -d vampamax -Atc 'SHOW server_version'
   ```

3. Build the images, apply migrations and create the owner account in an interactive terminal. Enter a username and confirm the hidden password when prompted. Then start the web application and worker.

   ```sh
   docker compose build web worker &&
   docker compose run --rm --no-deps -T web python manage.py migrate --noinput &&
   docker compose run --rm --no-deps web python manage.py bootstrap_owner &&
   docker compose up -d --wait web worker
   ```

4. Open `http://127.0.0.1:8000/companies/`, adjusting the port if necessary. Sign in and create a company with its first domain. Open its detail page to **Edit schedule**, **Edit sources** or **Manage queries**. Save a source before adding queries or credentials to it. The web service binds to loopback and PostgreSQL is accessible inside the Compose network.

## Restart and verify

Use the same Compose project, port and secrets directory. The database persists in the `postgres_data` volume. Use `docker compose port web 8000` to check the published port.

```sh
docker compose restart db web worker &&
docker compose up -d --wait db web worker &&
docker compose ps
```

Run the checks from the project root. The stage 2 script creates disposable projects, volumes and secrets and exercises worker recovery after interruption.

```sh
python3 -B tools/check_stage1.py --close
bash tools/check_stage2.sh
```

[Stage 2 acceptance](docs/etapa-2/aceptacion.md) · [Worker operations and recovery](docs/etapa-2/operacion.md) · [Setup decisions](docs/etapa-2/decisiones.md)

## Verify the monitor

Run `bash tools/check_stage2.sh` for the regression suite and `bash tools/check_monitor_restart.sh` for the offline restart rehearsal. The restart rehearsal uses a disposable database and confirms that the worker resumes the saved page in the same scheduled search.

For the walkthrough, use an isolated Compose installation with a fictional owner. Run `python manage.py prepare_monitor_smoke seed --web` in the web service to create two inactive fixture companies. Keep PostgreSQL on the private socket and run the fixture worker without a network. Keep the web service bound to loopback and open the address reported by `docker compose port web 8000`. The [Stage 4 acceptance record](docs/etapa-4/aceptacion.md#acta-416--16-de-diciembre-de-2026) describes the temporary Compose overrides and recorded results.

1. Sign in, open **Bruma Nácar** and **Orla Junco**, and use **Edit schedule** to set a monthly schedule and an every-24-hours schedule. Select the time zone, enter a future first due time, and choose **Save and activate**.
2. Pause Bruma from **Edit schedule**. In Orla's **Inventory**, check that its next due time advances and its scheduled search completes. Resume Bruma and check its next due time, current coverage, and any reason and retry time shown while a page is pending.
3. Open an inventory resource and check its **Evidence timeline**. Use **View previous observation** to compare evidence for a metadata change or a query-specific absence.

Stage 4 acceptance was completed on December 16, 2026. The regression suite, isolated worker restart, and authenticated walkthrough in local headless Chrome passed. PostgreSQL confirmed the browser results for the resumed search and its query-specific absence. [Stage 4 closure record](docs/etapa-4/aceptacion.md#cierre-del-recorrido-en-chrome-local)

## Verify content review

Run `bash tools/check_stage5.sh` for the A08–A12 and A19 acceptance checks with the isolated processor, then `bash tools/check_stage2.sh` for application regression. Both scripts use disposable Compose projects. [Stage 5 acceptance](docs/etapa-5/aceptacion.md#cierre-visual-en-chrome-local) closed on December 18, 2026 after a fictional ten-page walkthrough in a fresh local Chrome session, a PostgreSQL cross-check and cleanup.

## Verify analysis and budget

Run these checks from the project root. Each script builds the current checkout and uses its own disposable Compose project, PostgreSQL volume and fictional secrets. Test services have no network access or published ports; the checks use fictional Responses and OCR billing, with no live AI or Telegram delivery.

```sh
bash tools/check_stage6.sh analysis.test_acceptance
bash tools/check_stage2.sh
bash tools/check_stage5.sh analysis
bash tools/check_analysis_restart.sh
bash tools/check_analysis_browser.sh
```

The acceptance suite covers A04–A06, A13–A15 and A20 through authenticated Django requests with CSRF checks, page persistence, the PostgreSQL queue and ledger, and model-level human reviews. The analysis restart rehearsal interrupts a real fixture worker before reservation, after a possible send and after reconciliation. Application regression and worker restart results are recorded separately in the [Stage 6 acceptance record](docs/etapa-6/aceptacion.md).

From a company, open **Initial analysis batches** to review a prepared batch, reject it, request another decision or accept its frozen terms. Open **Analysis budget** to inspect the shared balance, company usage and pending work, or increase the current period's total limit. These actions require a private session. Analysis execution also requires a trusted execution context; the default worker has no provider credentials, transport or automatic data authorization.

The browser check additionally requires a local Chrome executable and Node.js with built-in `fetch` and `WebSocket`. On macOS it uses the standard Chrome application path; set `VAMPAMAX_CHROME` for another installation. It creates a fresh browser profile, clicks the private batch and budget forms, checks PostgreSQL, and removes its application resources and profile. Fictional screenshots remain in the evidence directory printed by the script. `check_stage5.sh analysis` runs content and analysis tests together with the real isolated processors, including checks omitted from the standard regression environment.

On December 20, 2026, the batch-view expectation was repaired and inventory tests gained cleanup of their derived queue rows. Regression passed 44 stage 1 tests and 619 Django tests, with five processor-dependent skips. A separate processor-enabled run passed 345 content/analysis tests without skips and 23 processor tests. The authenticated Chrome walkthrough confirmed balance 4 after consumption of 6, then balance 0 after increasing the limit to 13 and completing the waiting work. [Browser and PostgreSQL evidence](docs/etapa-6/aceptacion.md#verificación-adicional-del-20-de-diciembre-de-2026)

**Stage 6 closed with owner-approved exception E6-01 on December 20, 2026.** The [closure decision](docs/etapa-6/cierre.md) defers real model comparison, real transport and persistent execution limits, selection thresholds and the production model decision until before enabling live AI or starting the Stage 9 pilot, whichever comes first. Account retention evidence and specific data/spending authorization remain required. `compare_assessments` currently supports offline fictional comparisons only; `--run-approved ID --manifest PATH` does not enable real execution. Stage 7 verification uses fictional findings and has a separate, limited Telegram delivery authorization.

## Verify inbox and notifications

From a company, open **Inbox** to filter findings, inspect current and historical assessments, view permission requests and record a reasoned human review of the exact assessment. Open **Notifications** to configure installation-wide preferences and inspect **Delivery history**. The adopted schedule is 18:00 Europe/Paris. New high or critical incremental findings generate immediate alerts, all new incremental findings enter the summary, the initial batch is summary-only, and quiet days produce no summary. Budget exhaustion generates one notice per episode. Permission requests and operational errors remain in private views.

```sh
bash tools/check_stage6.sh inbox notifications analysis.test_acceptance
bash tools/check_stage2.sh
bash tools/check_stage5.sh
bash tools/check_notifications_restart.sh
bash tools/check_inbox_browser.sh
python3 -B tools/check_telegram_delivery.py --dry-run
```

The restart check uses a real disposable PostgreSQL cluster and worker with simulated Telegram transport. The Chrome check uses a fresh profile and a temporary loopback web service. The Telegram dry run requires compatible local images, as described in the [delivery test record](docs/etapa-7/telegram.md#reproducción-sin-red).

Telegram transport is disabled by default. Keep the token in an external protected file mounted only by the sender worker. Configure a confirmed owner private chat, matching authorized HTTPS origin and host, and complete preferences before any authorized enablement. The normal web settings allow loopback hosts; a permanent private HTTPS deployment requires separately verified Django host, cookie and CSRF settings. For setup, disabling transport, diagnosing events and closing uncertain delivery without resending, follow the [operations guide](docs/etapa-7/operacion.md).

**Stage 7 acceptance completed on December 21, 2026.** The current checkout passed the focused suite (292 tests), application regression (44 Stage 1 tests and 901 Django tests, five processor-dependent skips), and the isolated processor checks (83 content and 23 processor tests). The preceding restart and local Chrome checks passed. One authorized Telegram delivery of a fictional finding was accepted, and the owner confirmed the iPhone authentication and review flow with independent PostgreSQL verification. The physical history reload after saving was unverified. The temporary route was withdrawn and the single-use delivery authorization consumed. Permanent deployment, retention/deletion policy, A22 restore acceptance in Stage 9, and E6-01 remain pending. [Acceptance](docs/etapa-7/aceptacion.md) · [Closure](docs/etapa-7/cierre.md)

## License and credentials

VampaMax is distributed under the [MIT License](LICENSE). To use GrayHatWarfare, configure your own credential on the company detail page. The application encrypts it before storing it in PostgreSQL.
