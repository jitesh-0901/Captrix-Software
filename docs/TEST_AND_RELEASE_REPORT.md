# Current test and release status

Audit date: 2026-11-30

## Release decision

**Not approved for production audit conclusions or multinational use.** This report replaces the historical v1.0.0 verification claims previously in this file. A passing test suite is engineering evidence, not legal/accounting certification or production deployment evidence.

## Latest local verification

- Backend: 197 passed, 0 failed, 0 skipped with `CAPTRIX_ENABLE_DOCLING_NATIVE=False`.
- Frontend: 16 tests passed across 4 files.
- Frontend TypeScript/Vite build passed; Vite reports a ~718 kB main JavaScript chunk, above its 500 kB advisory limit.
- `oxlint` exits successfully but reports existing unused-variable/import and React hook warnings.
- `manage.py check`, `makemigrations --check --dry-run`, and `manage.py check --deploy` passed. Production requires explicit PostgreSQL/SSL and external encrypted media path declarations. The deploy check did not connect to a live production database or verify external encryption.
- Readiness endpoint tests cover PostgreSQL and production media mount failures; backup helper tests cover encrypted-volume configuration, credential-free command arguments, and archive verification.
- Production-mode API tests verify unauthenticated requests are denied across tenant collection endpoints and that an unassigned user receives no records across 18 financial API endpoints.
- The Windows OCR/PDF suite passed with native Docling disabled; `pdfplumber`/RapidOCR fallback is the default. Native Docling remains opt-in and must be validated on its target platform.
- Docker Compose scaffolding now defines a non-root Gunicorn API container, Nginx frontend, external PostgreSQL, encrypted media bind mount, and migration/static collection release job. YAML syntax was parsed locally; this workspace has no Docker engine, so container build/start and staging verification remain pending.

## Scope and validation limits

- Enabled statutory scope: India (IN), INR only. Other scopes are blocked.
- The synthetic acceptance fixture checks stated expected totals and arithmetic behavior. The expected values still require independent recomputation and approval by a qualified Indian CA/legal reviewer; see [India rule validation register](INDIA_RULE_VALIDATION_REGISTER.md).
- Security, privacy, production operations, and accounting/legal conclusions are not certified by these local tests. Review the [production readiness audit](PRODUCTION_READINESS_AUDIT.md) and [operations runbook](PRODUCTION_OPERATIONS_RUNBOOK.md) before deployment.
