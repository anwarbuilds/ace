# ACE operations

The current application is the Wine and Rose platform on GitHub branch **`main`**, hosted at **https://ace.opik.net**. The local workspace is a standalone `/home/ubuntu/Documents/ace-next` clone. Production uses `/opt/ace` and the `oracle` Compose project.

The local legacy stack and independent-comparison cron have been retired under the owner's 2026-10-30 consolidation authorization. Its database volume and private recovery archives remain preserved. Do not restart it, enable ID-based replication, import its records into production or install comparison jobs as routine setup. See [consolidation and recovery](../../docs/operations/platform-consolidation-2026-10-30.md). Earlier migration procedures are retained in the [historical archive](../../docs/archive/oracle-migration-before-consolidation-20261030.md), not active instructions.

## Production topology

Caddy exposes ports 80/443 and forwards to Next.js, which proxies FastAPI. PostgreSQL and the discovery scheduler use the internal Docker network. The API owns the separately authorized Gmail monitor. Source code is baked into service images; changing checkout files or pushing Git changes does not deploy them.

Always use the repository-root environment file explicitly:

```bash
cd /opt/ace
docker compose --env-file .env -f deploy/oracle/compose.yaml ps
curl -fsS https://ace.opik.net/healthz
```

Only the current Caddyfile is bind-mounted from the checkout. Preserve its contents and inode when aligning source. Never overwrite a mounted configuration as an incidental branch operation. `.env` is private, mode 600; do not print its values or expanded Compose configuration.

## Source and running revisions

Current web, API and scheduler are owner-approved exact tested **`1a08549550b765f40acc047dd0a82f684c3af58a`**, activated November 5, 2026 at 14:18 Pacific with migration 0051 (additive: `employer_leads`, `host_policies`). Built from an isolated exact-commit archive and merged by PR #29 as `caf1e12`. Images come from a Compose override, so never run `up` for a service without one: Compose would start stale `oracle-*:latest` images. Live images: `ace-chat1-backend:1a08549` (migrate, API, scheduler) and `ace-chat1-web:1a08549`. A scheduler started this way needs no `--wait`: its health check first runs five minutes after start, so wait for `ace_scheduler_ready` in its log. Private proof and rollback: `/opt/ace/private-backups/chat1-release-20261105T2137Z/`. The paragraphs below are the earlier records.

Previous web was owner-approved exact tested **`1e392636d1995533b7aa619340935f7ff5124842`**, activated November 3, 2026 at 17:26 Pacific for the assessment invitation headline. [PR #28](https://github.com/anwarbuilds/ace/pull/28) merged as `733b3b8`. The card now counts effective invitation emails and opens their exact receipt-date records; application-stage metrics remain separate. Existing spacing, removals, mobile layout and shared shell remain.

The image was built from an isolated exact-commit web archive. Production `/opt/ace` deliberately stays at checkout `8ec89cd` with its existing mounted Caddyfile edit, preserving the active inode. Web, API, scheduler and checkout revisions intentionally differ. Do not discard the proxy repair as drift.

Latest private backup/rollback: `/opt/ace/private-backups/assessment-headline-20261104T0115Z/`. The 588,173,913-byte backup passes gzip/catalog/full expansion without restore drill/pruning. Prior web `8ec89cd` is retained as `oracle-web:before-assessment-headline-20261104T0115Z`, with guarded unexecuted web-only rollback. Exact-source review 41752426083 passes 59 browser/2,499 backend cases plus types/lint/build. Actual installed read-only audits, compiled/public checks, both 19-table preservation comparisons, 375 API/audit hashes and unrelated services/configuration pass. Wider CI retains the known 22 extension-browser failures; overall CI is red. Owner-local proof: `artifacts/assessment-release-20261104/REVIEW.md`.

API remains **`a48d71be3a33a6188e8fa96f748b4b78ecd19ef0`**, Inbox parser 15/schema 0050. Scheduler remains `fca4673033dc92833bbf217182738026f414bf3d`. Only web changed. All other service identities/images/starts/mounts, protected rows, source hashes and .env/Caddy/Compose hashes/modes/inodes were preserved. Public SHA/assets/auth and read-only Analytics checks pass. These are dated observations, not instructions to rebuild services until revision labels agree. `/healthz` frontend SHA identifies web only. See the newest root LIVE record and [handoff](../../docs/HANDOFF.md).

Previous spacing release backup/rollback entry: `/opt/ace/private-backups/workspace-spacing-20261102T0038Z/`. The fresh 557,701,497-byte backup passes gzip/catalog/full expansion without a restore drill/pruning. Actual prior web `5244b5c` is retained as `oracle-web:before-workspace-spacing-20261102T0038Z` with guarded web-only rollback. Earlier backups/images remain. Never restore old SQL as image rollback. Review 41368020088 passes 59 browser, 2,499 backend/PostgreSQL, DOM/calculation checks and types/lint/build. Broader CI 41368120779 retains the exact known 22 extension-browser failures, with no new names. Public SHA/auth/assets, 375 source hashes, 19 protected tables, unrelated services/configuration and the single Gmail monitor lease are preserved. Actual 44-scope cohort/timing and 132-week/924-bucket read-only checks pass separately from fictional rendered captures. No backend business logic changed. The initial pre-cutover guard detected the existing Gmail connection moving from ready to error; its grant/other settings and all 19 protected table snapshots were unchanged. The original failed attempt is retained, and fresh strict pre/post checkpoints preserve that error state. No Gmail state change or repair was performed.

## Release procedure

A release, migration, production write, scheduler change or extension publication requires explicit approval for that specific operation. The consolidation authorization does not authorize any of them.

Before an approved release:

1. Review `ACE_NEXT_KNOWLEDGE.md`, current main and actual running images. Preserve newer integrated Inbox, discovery, auth and application work.
2. Record checkout status, service/container/image identities, schema, protected data and private configuration hashes. Inspect bind mounts.
3. Take a new consistent private backup with no retention pruning. Verify complete gzip integrity, PostgreSQL archive catalog and full expansion; use an isolated restore drill when appropriate. Retain exact rollback images. An archive list is not a restore drill.
4. Fetch main and fast-forward to the exact approved SHA only if tracked changes and mounted files are safe. Do not infer approval for newer source from approval for an older release.
5. Set `ACE_BUILD_SHA` to the full approved SHA and prepare only affected images. `prepare-release.sh` builds migrate/API/web but changes no containers; a schema-free release can instead build only its affected service images.
6. Activate only explicitly approved services. For a schema-free API/web release the scoped command is:

   ```bash
   docker compose --env-file .env -f deploy/oracle/compose.yaml up -d \
     --no-build --no-deps --wait --wait-timeout 180 api web
   ```

   A web-only release names only `web`. Do not trigger migrate, scheduler, PostgreSQL or Caddy through dependencies.
7. Verify exact running source/images, container health, public HTTPS, auth boundaries, served assets and protected data. Confirm all unrelated services and configuration remained unchanged. Report concurrent owner activity separately from cutover preservation.

Never run Compose `down`, remove volumes or restore old data as an application rollback. Roll back only the affected image after checking its retained identity; data compensation is a separate reviewed operation protecting later owner activity. Keep historical Gmail rechecks disabled and the stopped parser-7 operator stopped.

SSH access uses the owner's configured key and host. With `ssh ... 'bash -s'`, redirect commands that need no input from `/dev/null`; otherwise `compose exec -T` can consume the remaining script. Private evidence uses umask 077; public source/assets need normal read permissions.

## Backups

`backup.sh` and the supplied systemd service/timer support production PostgreSQL backups. The script performs retention cleanup, so do not use it for a preservation-only checkpoint. It keeps 14 days of nightly dumps at the top of the backup folder and never looks inside release folders.

Offsite copies (since 2026-11-28): when a private env file on the server sets `OCI_BACKUP_BUCKET` and the key settings, `backup.sh` calls `offsite-put.sh`, which encrypts the new dump with the owner's public key (GnuPG; the server holds no private key), uploads it under `nightly/` with its source and encrypted fingerprints as object metadata, refuses to pass a byte ceiling, never replaces an object and checks the stored size and fingerprints. A failed copy keeps the local dump and makes the job fail visibly. The server authenticates as itself (instance principal: a dynamic group naming the instance and a policy limited to one bucket, created by the owner); no account key is stored. `object-lifecycle-items.json` holds the bucket rules: nightly copies are deleted after 15 days and unfinished uploads after 2. Release-folder dumps are kept offsite under `release/<folder>/` in Archive storage, which needs a restore request (about an hour) before download; they are copied after each release, not by the nightly job. Remove a local dump only after its offsite copy has been checked against it. Restoring needs the owner's private key, kept off the server.

A backup stored only on the production VM is vulnerable to VM loss. Verify gzip integrity, catalog and a real isolated restore regularly. Do not restore into production as a test. Keep dumps, manifests with owner records and rollback material outside public Git.

## Authentication and configuration

Use [the production example](.env.example), never real values in documentation. Production uses `ACE_AUTH=required`; preserve the current owner account. Google sign-in and Gmail read-only OAuth have different callbacks and credentials. Do not replace working OAuth clients or infer Gmail authorization from Google sign-in. Email-code login/recovery depends on actual mail configuration; a template's setting does not prove what the running service uses.

## Local persistent development

Use a distinct Compose project and an empty development volume. The retired `ace` project/volume is recovery material, not the development database. From a fresh main clone with a local `.env` copied from the example:

```bash
docker compose -p ace-dev --env-file .env build migrate api web
docker compose -p ace-dev --env-file .env up -d postgres migrate api web
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:3000/healthz
```

These commands are for a new local development stack; they were not run against either retained or production data during consolidation. A scheduler is a separate deliberate local step. The [SQLite demo](../../README.md#local-setup) needs no containers or external polling and is the verified review path.

## Recovery and historical tooling

Keep `legacy-main-final` and the private `all-history.bundle`, Git database archive, workspace/configuration archive, final legacy dump and named recovery tags. Follow [recovery instructions](../../docs/operations/platform-consolidation-2026-10-30.md#recovery) in a separate directory/database. Historical comparison, installer and replica scripts remain preserved for forensic recovery; their presence is not authorization to run them.
