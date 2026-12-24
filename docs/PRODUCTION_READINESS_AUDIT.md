# Captrix software readiness and scope audit

Audit date: 2026-11-30

## Decision

**Not ready for production audit conclusions or multinational deployment.** This source and regression audit improved identity, tenant boundaries, evidence handling, and unsupported-scope behavior. It does not certify accounting calculations, statutory compliance, legal conclusions, or security. The verified rule coverage in this repository is India (IN) with INR, and even those outputs require qualified auditor review.

No software can promise a correct audit answer for arbitrary client records, incomplete evidence, or every country's current laws. The implementation now makes scope explicit and blocks unsupported inputs before processing; production readiness still requires independent security, legal, accounting, and operations reviews.

## Changes made

- Replaced the hardcoded Basic-auth test account with Django session login/logout, CSRF-protected state changes, a sign-in screen, and authenticated user identity. Removed anonymous behavior that selected or fabricated a CA user.
- Added production settings checks for an explicit secret, exact hosts/origins, secure cookies, HTTPS redirects, HSTS, and PostgreSQL with an explicit SSL mode. Production startup now refuses SQLite. Production API defaults require authentication.
- Added company ownership and engagement-scoped querysets, relation checks, authorization guards for destructive and approval actions, and negative tests for cross-tenant access.
- Removed fabricated company identifiers from quick-upload paths and disabled synthetic demo processing in production unless explicitly enabled.
- Removed bulk actions that claimed to verify evidence or clear audit exceptions without item-level review. Finalization remains blocked by outstanding gates.
- Added explicit company jurisdiction and functional currency fields. The migration marks pre-existing companies as unknown (`ZZ` / `XXX`) because their scope cannot be inferred safely. New API company creation requires both values.
- Added an India/INR support gate to report integrity checks and the ingestion pipeline. Unsupported companies are stopped at file validation, with a persisted blocker and no generated statutory pipeline output.
- Added company and engagement setup forms. Engagement and financial period creation is scoped, transactional, and reuses an existing matching period instead of creating a duplicate.
- Disabled Docling's native PDF pipeline by default on Windows because it caused process-level access violations. Set `CAPTRIX_ENABLE_DOCLING_NATIVE=True` only on machines where the native engine has been validated; the stable pdfplumber/RapidOCR fallbacks are used otherwise. Updated OCR/PDF coverage to verify fallback traceability.
- Added test-only settings to keep normal workflow tests in development mode; production authorization tests explicitly set `DEBUG=False`.
- Added a production endpoint authentication matrix and an 18-endpoint cross-tenant read isolation matrix across company, accounting, ingestion, reconciliation, audit, and reporting APIs.
- Expanded the synthetic acceptance case to compare statement revenue and profit-before-tax against the raw trial balance. This uncovered and corrected an outdated expected value for the fixture's "Other Operating Income" row.
- Added a production operations runbook and an India rule validation register. The rule register explicitly leaves independent CA/legal approval pending.
- Production now requires an absolute media mount outside the app directory plus an explicit encryption-at-rest operator confirmation. Readiness checks verify database connectivity and media-mount readability/writability and return 503 when either is unavailable.
- Added stdout logging configuration and a PostgreSQL custom-format backup helper that uses `PGPASSFILE`, requires an encrypted backup mount declaration, and verifies backups with `pg_restore --list`.
- Added Docker Compose scaffolding for a non-root Gunicorn backend, static frontend behind Nginx, external PostgreSQL, an operator-provided encrypted media mount, and a one-shot migration/static collection release job. The proxy must overwrite forwarded scheme headers; Docker runtime and staging behavior remain unverified because Docker is unavailable in this workspace.
- Corrected README claims that overstated calculation guarantees and statutory compliance; the supported scope and professional review limits are now explicit.

## Verification results

- Backend: all 197 tests passed with the Windows native Docling pipeline disabled; no tests were skipped.
- Frontend: 16 tests passed; production TypeScript/Vite build passed.
- Django system check, migration drift check, and production `check --deploy` passed with explicit secret, host/origin, PostgreSQL/SSL, and encrypted-media declarations. No live production PostgreSQL, media mount, backup target, or monitoring service was available, so these checks did not validate real external services or a deployment.
- Frontend lint exits successfully but reports many existing unused imports/state and React hook warnings.
- Vite warns that the main minified JavaScript bundle is about 718 kB, over its 500 kB warning threshold.
- The Windows Docling access violation is avoided in the default configuration. Explicitly enabling the native pipeline remains an operator risk until validated on the target machine. Warnings remain from ReportLab and DRF deprecations.
- Docker Compose YAML parses successfully, but image builds, container startup, and proxy behavior were not run because this workspace has no Docker engine.

## Remaining release blockers

1. **Jurisdiction and framework coverage:** only India/INR is treated as supported. No validated IFRS, US GAAP, tax or filing rule packs for other countries are present. Add each scope with domain-approved reference cases before enabling it.
2. **Audit correctness and evidence:** an auditor must verify source evidence, calculations, sampling, judgments, and report language. Passing tests cannot establish that a real audit opinion is correct.
3. **Security assurance:** API authentication and read tenant isolation have regression matrices, but MFA, account recovery and throttling, delegated user provisioning, tamper-resistant audit logs, write-action review, and independent penetration testing remain outstanding.
4. **Operations and privacy:** production PostgreSQL and an encrypted mounted media path are now required by settings, but no live database, encrypted mount, malware scanning, retention/deletion, backup restore drill, monitoring, incident response, or trusted proxy/TLS environment has been provisioned and validated. Environment flags are operator attestations, not proof of cloud encryption.
5. **Quality cleanup:** lint warnings and the large frontend bundle need review; upgrade the deprecated ReportLab/DRF paths as part of the supported runtime maintenance plan.

## Safe use

Use only synthetic or authorized records in a controlled environment. Configure company jurisdiction and functional currency from verified legal-entity records. Do not treat generated workpapers, exceptions, statements, or reports as a signed audit opinion; a qualified professional must review and approve them.
