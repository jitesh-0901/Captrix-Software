# Production operations runbook

This is a deployment checklist, not proof that a production environment exists. Do not upload real client records until every required control has an owner and has been exercised in a staging environment.

## 1. Runtime configuration

- Deploy on a supported Linux host behind a TLS-terminating reverse proxy. Run Django with a production WSGI server; never use `runserver`.
- Inject `.env.production.example` values from a secret manager. Do not store production secrets in Git, container images, shell history, or frontend variables.
- Production startup rejects SQLite and requires PostgreSQL configuration. Use a private network, TLS database connections, least-privilege roles, and managed credentials.
- Set exact `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, and `CSRF_TRUSTED_ORIGINS`. Ensure the proxy overwrites forwarded protocol headers and redirects external HTTP to HTTPS.
- Run migrations and static collection as a release job, then execute `manage.py check --deploy` with the production environment before traffic is enabled.
- A Docker Compose deployment scaffold is included in `compose.yaml`. It uses an external PostgreSQL service and requires a host bind mount for the encrypted media volume. The app container runs as UID 10001; provision that mount with write access for this UID. The included web container listens on loopback port 8080 and must sit behind a TLS reverse proxy. That proxy must overwrite `X-Forwarded-Proto` with the public request scheme; the app trusts this header only in the Compose profile, so do not expose the app/web containers directly to the public network.
- For a controlled staging host, copy `.env.production.example` to `.env.production`, set real values through a protected deployment mechanism, and restrict any temporary env file to the deployment operator (for example, mode 0600). Confirm the host media mount is encrypted and set `CAPTRIX_MEDIA_HOST_PATH` to its absolute path. Then build and run the release job before starting services: `docker compose --env-file .env.production build`, `docker compose --env-file .env.production --profile release run --rm captrix-release`, and `docker compose --env-file .env.production up -d`. Run `docker compose --env-file .env.production exec captrix-api python manage.py check --deploy` and verify readiness through the public HTTPS URL. Remove the temporary env file after secrets have been injected by the approved runtime mechanism.
- Docker Compose files are portable scaffolding. This workspace has no Docker engine, so image builds, container startup, reverse-proxy behavior, and staging health have not been exercised here.
- This deployment currently uses Django filesystem media storage on a persistent encrypted mount, not S3/object storage. Production requires an absolute `CAPTRIX_MEDIA_ROOT` outside the app directory and an operator confirmation that the mount is encrypted. The app readiness endpoint checks the mount exists and is readable/writable; it cannot prove the cloud volume encryption setting. Local `MEDIA_ROOT` is not a production backup strategy.

## 2. Release gates

1. Run backend tests with `CAPTRIX_ENABLE_DOCLING_NATIVE=False` on Windows; only enable native Docling on a separately validated host.
2. Run frontend tests, typecheck/build, lint, Django checks, migration drift checks, and cross-tenant authorization tests.
3. Apply the release to staging from the same image and environment configuration planned for production.
4. Have an authorized reviewer test sign-in, user provisioning, company assignment, upload/retrieval isolation, approvals, exports, and logout.
5. Review migration effects on legacy companies. Unknown legal scope must remain blocked until verified and entered.
6. Obtain an independent security review and qualified accounting/legal approval of the rule packs and outputs.

## 3. PostgreSQL backup and restore

- Use the managed database provider's encrypted, point-in-time backup service where available. Set retention and recovery-point objectives with the organization.
- Additionally create encrypted-at-rest logical backups with `backend/scripts/postgres_backup.py backup`. Configure `CAPTRIX_BACKUP_DIR`, `CAPTRIX_BACKUP_ENCRYPTION_AT_REST=True`, and a protected `PGPASSFILE`. The helper uses `pg_dump --format=custom`, verifies the archive with `pg_restore --list`, and never puts the database password in process arguments. Never put credentials on a command line.
- Verify a stored backup later with `python backend/scripts/postgres_backup.py verify <archive.dump>` on a host with PostgreSQL client tools installed.
- Verify each backup with `pg_restore --list`. Copy it to a separate account/region with retention lock if required by policy.
- At least quarterly, restore a recent backup into an isolated non-production database, run Django migrations/checks, and verify record counts, media object references, and application login. Record duration and gaps.
- Do not test restore over production. A production restore needs incident approval, a fresh pre-restore snapshot, a documented point-in-time target, and an authorized operator.
- Back up database and uploaded/generated files together. A database-only backup cannot recover files stored in media/object storage.

## 4. Monitoring and incident response

- Alert on authentication failures, authorization denials, repeated upload failures, storage/DB health, queue lag, disk space, and unexpected 5xx rates.
- `/api/health/` now returns 503 when PostgreSQL or the production media mount is unavailable. Configure the load balancer's readiness probe to use this endpoint and alert on sustained failures.
- Application logs use timestamp/level/logger/message output to stdout with `CAPTRIX_LOG_LEVEL`; forward them to a protected log service with retention and alert rules.
- Keep security logs access-controlled and tamper-resistant; exclude passwords, session cookies, CSRF tokens, and full financial records from logs.
- Document incident ownership, client notification requirements, credential rotation, containment, evidence preservation, and recovery validation.
- Test restore and incident procedures before onboarding clients; assign named owners and dates in the deployment record.

## 5. Current deployment blockers

This repository does not supply an approved cloud account, TLS proxy, production object store, secrets manager, managed PostgreSQL instance, MFA provider, monitoring/alerting service, or tested restore target. Configure and verify those external services before release. Passing local Django checks does not verify them.
