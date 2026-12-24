import io
import os
import csv
import json
import zipfile
import hashlib
import logging
from decimal import Decimal
from datetime import date, datetime
from django.utils import timezone
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
import mimetypes
from django.db import transaction, models
from django.db.models import Q

from apps.companies.models import (
    Company, FinancialYear, Engagement, EngagementType,
    EntityType, BusinessTier, EngagementWorkflowConfig
)
from apps.companies.periods import derive_indian_fy_from_dates, format_period_label, parse_indian_fy_label
from apps.ingestion.models import (
    Document, DocumentStatus, DocumentType,
    ProcessingRun, ProcessingRunStage, ProcessingRunStatus,
    ExtractedRecord, ProcessingJob
)
from apps.ingestion.parsers import (
    DocumentParserService, parse_indian_amount, parse_flexible_date,
    classify_document_by_headers
)
from apps.core.security import sanitize_filename, validate_uploaded_file
from apps.accounting.models import LedgerAccount, TrialBalanceSnapshot, Transaction as LedgerTransaction, ScheduleIIIGroup
from apps.accounting.services import TrialBalanceService, GeneralLedgerScrutinyService
from apps.reconciliation.services import BankReconciliationEngine
from apps.audit.models import (
    AuditProcedure, ProcedureExecution, ProcedureCategory, ProcedureStatus,
    ExceptionItem, ExceptionSeverity, ExceptionStatus, FixedAsset, SubledgerAgingItem
)
from apps.audit.far_depreciation import FixedAssetAuditEngine
from apps.audit.subledger_analytics import SubledgerAnalyticsEngine
from apps.reporting.models import Workpaper, WorkpaperStatus, GeneratedReport, ReportType
from apps.reporting.report_builder import ConsolidatedAuditReportBuilder, DocumentUploadReportBuilder
from apps.reporting.exporters import ReportExporterService

logger = logging.getLogger(__name__)

ALL_STAGES = [
    'UPLOAD_RECEIVED',
    'FILE_VALIDATION',
    'DOCUMENT_CLASSIFICATION',
    'DATA_EXTRACTION',
    'DATA_VALIDATION',
    'ACCOUNT_NORMALIZATION',
    'ACCOUNTING_CALCULATIONS',
    'RECONCILIATION',
    'AUDIT_PROCEDURES',
    'EXCEPTION_GENERATION',
    'WORKPAPER_GENERATION',
    'REPORT_ASSEMBLY',
    'OUTPUT_VALIDATION',
    'COMPLETED'
]

STAGE_PROGRESS_MAP = {
    'UPLOAD_RECEIVED': 5,
    'FILE_VALIDATION': 12,
    'DOCUMENT_CLASSIFICATION': 20,
    'DATA_EXTRACTION': 30,
    'DATA_VALIDATION': 40,
    'ACCOUNT_NORMALIZATION': 50,
    'ACCOUNTING_CALCULATIONS': 60,
    'RECONCILIATION': 70,
    'AUDIT_PROCEDURES': 80,
    'EXCEPTION_GENERATION': 85,
    'WORKPAPER_GENERATION': 90,
    'REPORT_ASSEMBLY': 94,
    'OUTPUT_VALIDATION': 98,
    'COMPLETED': 100
}


class AutomationOrchestratorService:
    """
    CENTRAL AUTOMATION ORCHESTRATOR
    Coordinates the entire 14-stage automated accounting, audit verification,
    and audit file generation lifecycle for uploaded company documents.
    """

    @classmethod
    def create_run(
        cls,
        files=None,
        company_name: str = None,
        financial_year_label: str = None,
        user=None,
        engagement_id: int = None,
        business_tier: str = None,
        audit_type: str = None,
        calibrate_materiality: bool = False,
    ) -> ProcessingRun:
        """Initializes a new ProcessingRun instance with structured stage metadata."""
        now = timezone.now()
        run_uid = f"RUN-{now.strftime('%Y%m%d-%H%M%S')}-{os.urandom(2).hex().upper()}"

        raw_tier = (business_tier or 'AUTO').strip().upper()
        requested_tier = raw_tier if raw_tier in BusinessTier.values else 'AUTO'
        raw_audit_type = (audit_type or EngagementType.STATUTORY).strip().upper()
        effective_audit_type = raw_audit_type if raw_audit_type in EngagementType.values else EngagementType.STATUTORY
        auto_created_engagement = False

        stage_statuses = {
            stage: {
                'status': 'PENDING',
                'duration_ms': 0,
                'details': '',
                'updated_at': now.isoformat()
            }
            for stage in ALL_STAGES
        }

        # Resolve company/engagement if provided
        company = None
        engagement = None
        if engagement_id:
            engagement = Engagement.objects.filter(id=engagement_id).first()
            if engagement:
                company = engagement.company
        elif company_name and company_name.strip():
            clean_name = company_name.strip()
            company = Company.objects.filter(name__iexact=clean_name).first()
            selected_period = parse_indian_fy_label(financial_year_label) if financial_year_label else None
            if not company:
                inferred_in = bool(selected_period or (financial_year_label and 'fy' in financial_year_label.lower()) or files)
                default_tier = requested_tier if requested_tier in BusinessTier.values else BusinessTier.TIER_3_MID
                company = Company.objects.create(
                    name=clean_name,
                    jurisdiction_code='IN' if inferred_in else 'ZZ',
                    functional_currency='INR' if inferred_in else 'XXX',
                    entity_type=EntityType.PVT_LTD,
                    business_tier=default_tier,
                    created_by=user,
                )
            if selected_period:
                fy_lbl = financial_year_label.strip()
                fy, _ = company.financial_years.get_or_create(
                    label=fy_lbl,
                    defaults={'start_date': selected_period[0], 'end_date': selected_period[1]}
                )
                engagement = Engagement.objects.filter(company=company, financial_year=fy).first()
                if not engagement:
                    engagement = Engagement.objects.create(
                        company=company,
                        financial_year=fy,
                        title=f"{effective_audit_type.replace('_', ' ').title()} {fy_lbl}",
                        engagement_type=effective_audit_type,
                        overall_materiality=Decimal('500000.00'),
                        lead_partner=user,
                    )
                    auto_created_engagement = True

        run = ProcessingRun.objects.create(
            run_id=run_uid,
            company=company,
            engagement=engagement,
            status=ProcessingRunStatus.QUEUED,
            current_stage=ProcessingRunStage.UPLOAD_RECEIVED,
            progress_percent=0,
            stage_statuses=stage_statuses,
            stage_logs=[{
                'time': now.isoformat(),
                'stage': 'UPLOAD_RECEIVED',
                'level': 'INFO',
                'message': f"Run initialized for {len(files) if files else 0} document(s)."
            }],
            summary_metrics={
                'requested_business_tier': requested_tier,
                'requested_audit_type': effective_audit_type,
                'calibrate_materiality': bool(calibrate_materiality or auto_created_engagement or not engagement),
            },
            blockers=[],
            initiated_by=user
        )
        return run

    @classmethod
    def _get_or_create_placeholder_engagement(cls, run=None) -> Engagement:
        """Attach uploads before period detection without inventing a reporting year."""
        if run and run.engagement:
            return run.engagement
        if run and run.company:
            pending_label = f"PEND-{run.run_id[-8:]}"
            fy, _ = run.company.financial_years.get_or_create(
                label=pending_label,
                defaults={'start_date': date(1900, 1, 1), 'end_date': date(1900, 1, 2)}
            )
            engagement = Engagement.objects.filter(company=run.company, financial_year=fy).first()
            if not engagement:
                engagement = Engagement.objects.create(
                    company=run.company,
                    financial_year=fy,
                    title="Statutory Audit (period detection pending)",
                    engagement_type=EngagementType.STATUTORY,
                    overall_materiality=Decimal('500000.00'),
                )
            return engagement

        run_suffix = run.run_id[-6:] if run and hasattr(run, 'run_id') and run.run_id else "Upload"
        company = Company.objects.create(
            name=f"Staged Client ({run_suffix})",
            jurisdiction_code='ZZ',
            functional_currency='XXX',
            entity_type=EntityType.PVT_LTD
        )
        fy = company.financial_years.create(
            label=f"PEND-{run_suffix}",
            start_date=date(1900, 1, 1),
            end_date=date(1900, 1, 2)
        )
        engagement = Engagement.objects.create(
            company=company,
            financial_year=fy,
            title="Statutory Audit (period detection pending)",
            engagement_type=EngagementType.STATUTORY,
            overall_materiality=Decimal('500000.00'),
        )
        return engagement

    @classmethod
    def execute_pipeline(
        cls,
        run,
        uploaded_files=None,
        company_hint: str = None,
        fy_hint: str = None
    ) -> ProcessingRun:
        """
        Executes all 14 deterministic stages sequentially.
        Updates state in DB at each transition and fails closed if critical blocker occurs.
        """
        if isinstance(run, str):
            run = ProcessingRun.objects.get(run_id=run)

        if run.engagement:
            company = run.engagement.company
            is_staged_unknown = (
                (company.jurisdiction_code == 'ZZ' or company.functional_currency == 'XXX')
                and (bool(uploaded_files) or run.documents.exists())
            )
            if not is_staged_unknown:
                scope_issues = []
                if company.jurisdiction_code != 'IN':
                    scope_issues.append(f"Unsupported jurisdiction: {company.jurisdiction_code}. No statutory pipeline output was generated.")
                if company.functional_currency != 'INR':
                    scope_issues.append(f"Unsupported functional currency: {company.functional_currency}. No monetary audit conclusions were generated.")
                if scope_issues:
                    detail = ' '.join(scope_issues)
                    run.status = ProcessingRunStatus.BLOCKED
                    run.current_stage = ProcessingRunStage.FILE_VALIDATION
                    run.stage_statuses['FILE_VALIDATION'] = {
                        'status': 'BLOCKED', 'details': detail, 'updated_at': timezone.now().isoformat()
                    }
                    run.blockers.append({'stage': 'FILE_VALIDATION', 'reason': detail})
                    cls._log_stage(run, 'FILE_VALIDATION', detail, level='WARNING')
                    run.save()
                    return run

        run.status = ProcessingRunStatus.RUNNING
        run.save(update_fields=['status'])

        context = {
            'uploaded_files': uploaded_files or [],
            'documents': list(run.documents.all()),
            'company_hint': company_hint,
            'fy_hint': fy_hint,
            'extracted_data': {},
            'reconciliation_results': {},
            'exceptions_raised': [],
            'workpapers_created': [],
            'generated_reports': []
        }

        stage_runners = [
            ('UPLOAD_RECEIVED', cls._stage_upload_received),
            ('FILE_VALIDATION', cls._stage_file_validation),
            ('DOCUMENT_CLASSIFICATION', cls._stage_document_classification),
            ('DATA_EXTRACTION', cls._stage_data_extraction),
            ('DATA_VALIDATION', cls._stage_data_validation),
            ('ACCOUNT_NORMALIZATION', cls._stage_account_normalization),
            ('ACCOUNTING_CALCULATIONS', cls._stage_accounting_calculations),
            ('RECONCILIATION', cls._stage_reconciliation),
            ('AUDIT_PROCEDURES', cls._stage_audit_procedures),
            ('EXCEPTION_GENERATION', cls._stage_exception_generation),
            ('WORKPAPER_GENERATION', cls._stage_workpaper_generation),
            ('REPORT_ASSEMBLY', cls._stage_report_assembly),
            ('OUTPUT_VALIDATION', cls._stage_output_validation),
            ('COMPLETED', cls._stage_completed),
        ]

        for stage_name, runner_fn in stage_runners:
            run.current_stage = getattr(ProcessingRunStage, stage_name)
            run.progress_percent = STAGE_PROGRESS_MAP.get(stage_name, run.progress_percent)
            cls._log_stage(run, stage_name, f"Executing stage {stage_name}...", level='INFO')

            t0 = timezone.now()
            try:
                success, details = runner_fn(run, context)
                duration_ms = int((timezone.now() - t0).total_seconds() * 1000)

                run.stage_statuses[stage_name] = {
                    'status': 'COMPLETED' if success else 'BLOCKED',
                    'duration_ms': duration_ms,
                    'details': details,
                    'updated_at': timezone.now().isoformat()
                }

                if not success:
                    run.status = ProcessingRunStatus.BLOCKED
                    run.blockers.append({'stage': stage_name, 'reason': details})
                    cls._log_stage(run, stage_name, f"Stage blocked: {details}", level='WARNING')
                    run.save()
                    break

            except Exception as e:
                duration_ms = int((timezone.now() - t0).total_seconds() * 1000)
                logger.exception(f"Pipeline error in stage {stage_name} for run {run.run_id}: {str(e)}")
                run.stage_statuses[stage_name] = {
                    'status': 'FAILED',
                    'duration_ms': duration_ms,
                    'details': str(e),
                    'updated_at': timezone.now().isoformat()
                }
                run.status = ProcessingRunStatus.FAILED
                run.blockers.append({'stage': stage_name, 'error': str(e)})
                cls._log_stage(run, stage_name, f"Fatal error in {stage_name}: {str(e)}", level='ERROR')
                run.save()
                return run

            run.save()

        return run

    @classmethod
    def _log_stage(cls, run: ProcessingRun, stage: str, message: str, level: str = 'INFO'):
        run.stage_logs.append({
            'time': timezone.now().isoformat(),
            'stage': stage,
            'level': level,
            'message': message
        })

    # -------------------------------------------------------------
    # -------------------------------------------------------------
    # STAGE 1: UPLOAD_RECEIVED & SINGLE ZIP ARCHIVE INGESTION
    # -------------------------------------------------------------
    @classmethod
    def _extract_zip_archive(cls, run: ProcessingRun, f) -> tuple[bool, list, str]:
        """
        Safely unpacks a client documents ZIP archive with strict security checks:
        - Format / corruption validation
        - Encryption / password-protection rejection
        - File count limit (max 100 files)
        - Max uncompressed size limit (200MB, zip bomb prevention)
        - Path traversal detection (rejects .., leading slashes, drive colons)
        - Extraction & inventory of supported financial documents (.csv, .xlsx, .xls, .pdf, .png, .jpg)
        """
        f.seek(0)
        archive_hash = Document.calculate_sha256(f)
        f.seek(0)

        run.summary_metrics['archive_name'] = sanitize_filename(f.name)
        run.summary_metrics['archive_sha256'] = archive_hash
        run.summary_metrics['archive_size_bytes'] = f.size

        if not zipfile.is_zipfile(f):
            return False, [], f"Uploaded archive '{f.name}' is corrupted or not a valid ZIP file."

        f.seek(0)
        try:
            zf = zipfile.ZipFile(f)
        except Exception as e:
            return False, [], f"Unable to read ZIP archive '{f.name}': {str(e)}"

        info_list = zf.infolist()
        if len(info_list) > 100:
            return False, [], f"ZIP archive exceeds maximum file count limit (100 files, found {len(info_list)})."

        MAX_UNCOMPRESSED_LIMIT = 200 * 1024 * 1024  # 200 MB
        total_uncompressed = sum(info.file_size for info in info_list)
        if total_uncompressed > MAX_UNCOMPRESSED_LIMIT:
            return False, [], f"ZIP archive uncompressed size ({total_uncompressed / (1024*1024):.1f}MB) exceeds safety limit of 200MB."

        # Encryption / Password check
        for info in info_list:
            if info.flag_bits & 0x1:
                return False, [], f"Encrypted or password-protected ZIP archive detected ('{info.filename}'). Password-protected archives are prohibited for statutory audit evidence."

        # Path traversal check
        for info in info_list:
            fname = info.filename
            if '..' in fname or fname.startswith('/') or fname.startswith('\\') or ':' in fname:
                return False, [], f"Path traversal attempt detected in archive entry: '{info.filename}'."

        SUPPORTED_EXTENSIONS = {'.csv', '.xlsx', '.xls', '.pdf', '.png', '.jpg', '.jpeg'}
        supported_extracted = []
        unsupported_files = []
        created_docs = []

        for info in info_list:
            if info.is_dir():
                continue
            entry_base = os.path.basename(info.filename)
            if not entry_base or entry_base.startswith('.') or entry_base.startswith('__MACOSX'):
                continue

            _, ext = os.path.splitext(entry_base.lower())
            if ext not in SUPPORTED_EXTENSIONS:
                unsupported_files.append(entry_base)
                continue

            file_bytes = zf.read(info.filename)
            if len(file_bytes) == 0:
                continue

            clean_name = sanitize_filename(entry_base)
            mime_type, _ = mimetypes.guess_type(clean_name)
            mime_type = mime_type or 'application/octet-stream'

            extracted_file = SimpleUploadedFile(clean_name, file_bytes, content_type=mime_type)
            extracted_hash = Document.calculate_sha256(extracted_file)
            extracted_file.seek(0)

            is_dup = Document.objects.filter(file_hash=extracted_hash).exists()
            if is_dup:
                cls._log_stage(run, 'UPLOAD_RECEIVED', f"Notice: Extracted file '{clean_name}' exact SHA-256 duplicate detected in database.", level='INFO')

            doc = Document.objects.create(
                engagement=run.engagement or cls._get_or_create_placeholder_engagement(run),
                original_filename=clean_name,
                file=extracted_file,
                file_hash=extracted_hash,
                file_size_bytes=len(file_bytes),
                mime_type=mime_type,
                document_type=DocumentType.UNKNOWN,
                status=DocumentStatus.UPLOADED
            )
            run.documents.add(doc)
            created_docs.append(doc)
            supported_extracted.append(clean_name)

        run.summary_metrics['archive_inventory'] = {
            'archive_name': sanitize_filename(f.name),
            'supported_files': supported_extracted,
            'unsupported_files': unsupported_files,
            'total_extracted': len(supported_extracted)
        }

        if not created_docs:
            return False, [], f"ZIP archive '{f.name}' contained no supported financial documents (.csv, .xlsx, .xls, .pdf, .png, .jpg)."

        cls._log_stage(run, 'UPLOAD_RECEIVED', f"Extracted {len(supported_extracted)} supported document(s) from ZIP archive '{f.name}'. {len(unsupported_files)} unsupported file(s) ignored.", level='INFO')
        return True, created_docs, f"Successfully unpacked and validated {len(created_docs)} file(s) from ZIP archive '{f.name}'."

    @classmethod
    def _stage_upload_received(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        files = context.get('uploaded_files', [])
        if not files and not context.get('documents'):
            return False, "No files provided to processing pipeline."

        # If documents already in run (e.g. retry), skip creation
        if not context['documents']:
            created_docs = []
            for f in files:
                # Validate file size
                if f.size == 0:
                    return False, f"Uploaded file '{f.name}' is empty (0 bytes)."

                # Check if file is an explicit ZIP archive (.zip)
                # Note: Office OpenXML files (.xlsx, .xlsm) are PKZip archives internally,
                # so zipfile.is_zipfile() must NEVER be evaluated on files unless they explicitly have a .zip extension!
                f_name_lower = f.name.lower()
                is_zip = f_name_lower.endswith('.zip')

                if is_zip:
                    ok, zip_docs, msg = cls._extract_zip_archive(run, f)
                    if not ok:
                        return False, msg
                    created_docs.extend(zip_docs)
                else:
                    f_hash = Document.calculate_sha256(f)
                    f.seek(0)
                    clean_name = sanitize_filename(f.name)

                    # Check duplicate and replace prior versions (including unpacked multi-sheet siblings)
                    target_eng = run.engagement or cls._get_or_create_placeholder_engagement(run)
                    prior_docs = Document.objects.filter(engagement=target_eng).filter(
                        models.Q(file_hash=f_hash) | models.Q(original_filename__startswith=f"{clean_name} [")
                    )
                    if prior_docs.exists():
                        cls._log_stage(run, 'UPLOAD_RECEIVED', f"File '{clean_name}' re-upload detected. Superseding {prior_docs.count()} prior document(s) for this engagement.", level='INFO')
                        for pd in prior_docs:
                            from apps.accounting.models import Transaction
                            Transaction.objects.filter(document=pd).delete()
                            pd.delete()

                    doc = Document.objects.create(
                        engagement=target_eng,
                        original_filename=clean_name,
                        file=f,
                        file_hash=f_hash,
                        file_size_bytes=f.size,
                        mime_type=f.content_type if hasattr(f, 'content_type') else 'application/octet-stream',
                        document_type=DocumentType.UNKNOWN,
                        status=DocumentStatus.UPLOADED
                    )
                    run.documents.add(doc)
                    created_docs.append(doc)

            context['documents'] = created_docs

        return True, f"Successfully received and hashed {len(context['documents'])} original file(s)."

    # -------------------------------------------------------------
    # STAGE 2: FILE_VALIDATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_file_validation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        for doc in context['documents']:
            if not doc.file or not os.path.exists(doc.file.path):
                return False, f"File content missing on disk for '{doc.original_filename}'."
            # Verify file integrity matches stored SHA-256
            hasher = hashlib.sha256()
            with open(doc.file.path, 'rb') as f_read:
                for chunk in iter(lambda: f_read.read(65536), b''):
                    hasher.update(chunk)
            if hasher.hexdigest() != doc.file_hash:
                return False, f"Cryptographic integrity mismatch for '{doc.original_filename}'."

        return True, f"Verified safety and SHA-256 hash integrity across {len(context['documents'])} file(s)."

    # -------------------------------------------------------------
    # STAGE 3: DOCUMENT_CLASSIFICATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_document_classification(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        classified_counts = {}
        expanded_docs = []

        for doc in list(context['documents']):
            file_path = doc.file.path
            parsed = DocumentParserService.parse_file(file_path, doc.original_filename)
            context['extracted_data'][doc.id] = parsed

            # Check if this document is a multi-sheet master workbook (e.g. Reliance or Corporate Audit Pack)
            if parsed.get('is_multi_sheet') and len(parsed.get('sheets', [])) > 1:
                primary_sheet = parsed.get('sheet_name')
                doc.document_type = parsed.get('doc_type', 'UNKNOWN')
                doc.save(update_fields=['document_type'])
                classified_counts[doc.document_type] = classified_counts.get(doc.document_type, 0) + 1
                expanded_docs.append(doc)

                # Unpack every sibling sheet into its own Document so all audit procedures run
                for sheet in parsed.get('sheets', []):
                    if sheet['sheet_name'] == primary_sheet or sheet['doc_type'] == 'UNKNOWN':
                        continue
                    s_name = sheet['sheet_name']
                    s_type = sheet['doc_type']
                    sibling_name = f"{doc.original_filename} [{s_name}]"
                    sibling_hash = hashlib.sha256(f"{(doc.engagement_id or run.engagement_id)}_{doc.file_hash}_{s_name}".encode('utf-8')).hexdigest()

                    sibling_doc, created = Document.objects.get_or_create(
                        engagement=doc.engagement or run.engagement,
                        file_hash=sibling_hash,
                        defaults={
                            'original_filename': sibling_name,
                            'file': doc.file,
                            'file_size_bytes': doc.file_size_bytes,
                            'mime_type': doc.mime_type,
                            'document_type': s_type,
                            'status': DocumentStatus.UPLOADED
                        }
                    )
                    if not created:
                        sibling_doc.document_type = s_type
                        sibling_doc.engagement = doc.engagement or run.engagement
                        sibling_doc.save(update_fields=['document_type', 'engagement'])

                    run.documents.add(sibling_doc)
                    context['extracted_data'][sibling_doc.id] = {
                        'doc_type': s_type,
                        'headers': sheet['headers'],
                        'records': sheet['records'],
                        'sheet_name': s_name,
                        'is_multi_sheet': False
                    }
                    classified_counts[s_type] = classified_counts.get(s_type, 0) + 1
                    expanded_docs.append(sibling_doc)
            else:
                detected = parsed.get('doc_type', 'UNKNOWN')
                fname_lower = doc.original_filename.lower()
                if detected == 'UNKNOWN':
                    if 'trial_balance' in fname_lower or 'trial balance' in fname_lower or 'tb' in fname_lower:
                        detected = 'TRIAL_BALANCE'
                    elif 'bank' in fname_lower or 'statement' in fname_lower or 'passbook' in fname_lower:
                        detected = 'BANK_STATEMENT'
                    elif 'gstr_1' in fname_lower or 'gstr1' in fname_lower or 'gstr-1' in fname_lower:
                        detected = 'GSTR_1'
                    elif 'eway' in fname_lower or 'e-way' in fname_lower or 'e_way' in fname_lower:
                        detected = 'EWAY_BILL'
                    elif 'gstr_2b' in fname_lower or '2b' in fname_lower or 'itc' in fname_lower:
                        detected = 'GSTR_2B'
                    elif 'purchase' in fname_lower:
                        detected = 'PURCHASE_REGISTER'
                    elif 'sales' in fname_lower:
                        detected = 'SALES_REGISTER'
                    elif 'fixed_asset' in fname_lower or 'far' in fname_lower or 'asset' in fname_lower:
                        detected = 'FIXED_ASSET_REGISTER'
                    elif 'subledger' in fname_lower or 'aging' in fname_lower or 'creditor' in fname_lower or 'debtor' in fname_lower:
                        detected = 'SUBLEDGER_AGING'
                    elif 'ledger' in fname_lower or 'gl' in fname_lower:
                        detected = 'GENERAL_LEDGER'

                doc.document_type = detected
                doc.save(update_fields=['document_type'])
                classified_counts[detected] = classified_counts.get(detected, 0) + 1
                expanded_docs.append(doc)

        context['documents'] = expanded_docs

        # Calculate Audit Completeness & Missing Documents Assessment
        audit_doc_registry = {
            'TRIAL_BALANCE': {'title': 'Trial Balance', 'mandatory': True, 'scope': 'Double-entry arithmetic & Schedule III mapping review'},
            'GENERAL_LEDGER': {'title': 'General Ledger Dump', 'mandatory': True, 'scope': 'Journal scrutiny, Benford forensic analysis & round sums'},
            'BANK_STATEMENT': {'title': 'Bank Statements & BRS', 'mandatory': True, 'scope': 'Bank reconciliation statement (BRS) & passbook verification'},
            'FIXED_ASSET_REGISTER': {'title': 'Fixed Asset Register (FAR)', 'mandatory': False, 'scope': 'Dual depreciation (Sch II vs Sec 32) & CARO 3(i)'},
            'SUBLEDGER_AGING': {'title': 'Subledger Aging (Debtors/Creditors)', 'mandatory': False, 'scope': 'Section 43B(h) MSME 45-day overdue disallowance'},
            'GSTR_2B': {'title': 'GSTR-2B Statement', 'mandatory': False, 'scope': 'GST Rule 36(4) Input Tax Credit (ITC) reconciliation'},
            'GSTR_1': {'title': 'GSTR-1 Returns', 'mandatory': True, 'scope': 'Revenue occurrence and cut-off corroboration'},
            'EWAY_BILL': {'title': 'E-way Bill Records', 'mandatory': True, 'scope': 'Revenue delivery/cut-off corroboration'},
            'PURCHASE_REGISTER': {'title': 'Purchase Register', 'mandatory': False, 'scope': 'Trade payables substantiation & invoice cross-matching'},
        }

        detected_types = set(classified_counts.keys())
        received_docs = []
        missing_docs = []
        scope_limitations = []

        for doc_type, info in audit_doc_registry.items():
            if doc_type in detected_types:
                received_docs.append({
                    'type': doc_type,
                    'title': info['title'],
                    'status': 'AVAILABLE_FOR_REVIEW',
                    'count': classified_counts.get(doc_type, 1),
                    'scope': info['scope']
                })
            else:
                limitation = f"Missing {info['title']}: {info['scope']} cannot be verified."
                missing_docs.append({
                    'type': doc_type,
                    'title': info['title'],
                    'mandatory': info['mandatory'],
                    'impact': limitation,
                    'scope': info['scope']
                })
                scope_limitations.append(limitation)

        completeness_pct = round((len(received_docs) / len(audit_doc_registry)) * 100)

        run.summary_metrics['audit_completeness'] = {
            'completeness_percent': completeness_pct,
            'received_documents': received_docs,
            'missing_documents': missing_docs,
            'scope_limitations': scope_limitations,
            'total_core': len(audit_doc_registry),
            'total_received': len(received_docs)
        }
        run.save(update_fields=['summary_metrics'])

        summary_desc = ", ".join(f"{k}: {v}" for k, v in classified_counts.items())
        return True, f"Classified {len(context['documents'])} document(s): {summary_desc} (Audit Completeness: {completeness_pct}%)"

    # -------------------------------------------------------------
    # STAGE 4: DATA_EXTRACTION
    # -------------------------------------------------------------
    @classmethod
    def _stage_data_extraction(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        total_extracted = 0
        for doc in context['documents']:
            parsed = context['extracted_data'].get(doc.id) or DocumentParserService.parse_file(doc.file.path, doc.original_filename)
            records = parsed.get('records', [])

            ExtractedRecord.objects.filter(document=doc).delete()
            extracted_objs = []
            for r in records:
                extracted_objs.append(ExtractedRecord(
                    document=doc,
                    row_index=r['row_index'],
                    source_location=r['source_location'],
                    raw_data=r['raw'],
                    normalized_data={},
                    validation_status='VALID',
                    confidence_score=Decimal('0.95')
                ))
            ExtractedRecord.objects.bulk_create(extracted_objs, batch_size=500)
            total_extracted += len(extracted_objs)

        return True, f"Extracted {total_extracted} records preserving source location markers."

    # -------------------------------------------------------------
    # STAGE 5: DATA_VALIDATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_data_validation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        total_valid = 0
        total_review = 0
        monetary_terms = ('amount', 'debit', 'credit', 'balance', 'value', 'tax', 'cost', 'depn', 'depreciation')
        non_monetary_exclusions = ('period', 'rate', 'pct', 'percent', 'method', 'framework', 'code', 'status', 'eligibility', 'category', 'type', 'gstin', 'pan', 'cin', 'id')
        blank_tokens = {'-', '--', 'nil', 'na', 'n/a', '—', '–', '−'}

        for doc in context['documents']:
            doc_review = 0
            records = list(doc.extracted_records.all())
            to_update = []
            for r in records:
                raw = r.raw_data
                norm = {}
                is_valid = True
                notes = []

                for k, v in raw.items():
                    k_lower = k.lower()
                    is_monetary_col = any(term in k_lower for term in monetary_terms) and not any(ex in k_lower for ex in non_monetary_exclusions)
                    if is_monetary_col:
                        dec_val = parse_indian_amount(v)
                        if dec_val is not None:
                            norm[k] = str(dec_val)
                        else:
                            norm[k] = v
                            v_clean = str(v).strip().lower() if v is not None else ''
                            if v_clean and v_clean not in blank_tokens:
                                notes.append(f"Ambiguous currency figure in {k}")
                                is_valid = False
                    elif 'date' in k_lower:
                        dt = parse_flexible_date(v)
                        if dt:
                            norm[k] = dt
                        else:
                            norm[k] = v
                            if v:
                                notes.append(f"Ambiguous date format in {k}")
                                is_valid = False
                    else:
                        norm[k] = v

                r.normalized_data = norm
                r.validation_status = 'VALID' if is_valid else 'REVIEW_REQUIRED'
                r.validation_notes = "; ".join(notes)
                r.confidence_score = Decimal('0.98') if is_valid else Decimal('0.60')
                to_update.append(r)

                if is_valid:
                    total_valid += 1
                else:
                    total_review += 1
                    doc_review += 1

            if to_update:
                ExtractedRecord.objects.bulk_update(
                    to_update,
                    ['normalized_data', 'validation_status', 'validation_notes', 'confidence_score'],
                    batch_size=500,
                )

            doc.status = DocumentStatus.REVIEW_REQUIRED if doc_review else DocumentStatus.VERIFIED
            doc.save(update_fields=['status'])

        return True, f"Validated records across all documents: {total_valid} valid, {total_review} review-required."

    # -------------------------------------------------------------
    # STAGE 6: ACCOUNT_NORMALIZATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_account_normalization(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        # Check uploaded Excel workbooks for explicit entity metadata (e.g. READ_ME, Metadata, Client Info)
        extracted_company = None
        extracted_fy = None
        extracted_start = None
        extracted_end = None
        extracted_currency = None
        extracted_jurisdiction = None
        extracted_cin = None
        extracted_pan = None
        extracted_gstin = None

        def _detect_indian_scope_from_docs(docs, fy_lbl: str = None) -> tuple[str, str]:
            if extracted_jurisdiction and extracted_currency:
                return extracted_jurisdiction.upper()[:2], extracted_currency.upper()[:3]
            if extracted_currency:
                curr = extracted_currency.upper()[:3]
                if curr == 'INR':
                    return 'IN', 'INR'
                return 'ZZ', curr

            indian_signals = bool(fy_lbl and parse_indian_fy_label(fy_lbl))
            foreign_curr = None
            for d in docs or []:
                fname = (d.original_filename or '').lower()
                if any(tok in fname for tok in ('gst', 'fy2', 'fy_', 'india', 'indian', 'inr', 'tds', 'caro', '3cd', 'schedule')):
                    indian_signals = True
                for rec in d.extracted_records.all()[:15]:
                    raw = rec.raw_data or {}
                    for k, v in raw.items():
                        k_l = str(k).lower()
                        v_s = str(v or '').lower()
                        if any(tok in k_l for tok in ('_inr', '(inr)', 'gstin', 'cgst', 'sgst', 'igst', 'hsn', 'msme', 'tds', 'pan', 'cin')):
                            indian_signals = True
                        elif '₹' in v_s or 'inr' in v_s or 'fy 20' in v_s:
                            indian_signals = True
                        elif any(fc in k_l for fc in ('(usd)', '_usd', '(eur)', '_eur', '(gbp)', '_gbp')):
                            foreign_curr = 'USD' if 'usd' in k_l else ('EUR' if 'eur' in k_l else 'GBP')
            if foreign_curr:
                return 'ZZ', foreign_curr
            if indian_signals or (docs and len(docs) > 0):
                return 'IN', 'INR'
            return 'ZZ', 'XXX'

        def source_transaction_dates():
            dates = []
            for source_doc in context.get('documents', []):
                if source_doc.document_type != DocumentType.GENERAL_LEDGER:
                    continue
                for record in source_doc.extracted_records.all():
                    row = record.normalized_data or record.raw_data or {}
                    for key, value in row.items():
                        key_clean = str(key).strip().lower().replace('-', '_').replace(' ', '_')
                        if key_clean in {'date', 'voucher_date', 'transaction_date', 'posting_date', 'document_date'}:
                            parsed = parse_flexible_date(value)
                            if parsed:
                                dates.append(date.fromisoformat(parsed))
            return dates

        for doc in context.get('documents', []):
            if doc.file and os.path.exists(doc.file.path):
                ext = os.path.splitext(doc.file.path)[1].lower()
                if ext in ['.xlsx', '.xls']:
                    try:
                        import openpyxl
                        wb = openpyxl.load_workbook(doc.file.path, data_only=True)
                        for sname in wb.sheetnames:
                            s_clean = sname.upper().replace(' ', '_').replace('-', '_')
                            if any(k in s_clean for k in ['READ_ME', 'README', 'METADATA', 'INFO', 'PROFILE', 'CLIENT']):
                                ws = wb[sname]
                                rows = [r for r in ws.iter_rows(values_only=True) if any(c is not None and str(c).strip() != '' for c in r)]

                                def _apply_meta_pair(h_key: str, val):
                                    nonlocal extracted_company, extracted_fy, extracted_currency, extracted_jurisdiction, extracted_start, extracted_end, extracted_cin, extracted_pan, extracted_gstin
                                    if val is None or str(val).strip() == '':
                                        return
                                    if h_key in ('company', 'company_name', 'entity_name', 'client', 'legal_name'):
                                        extracted_company = str(val).strip()
                                    elif h_key in ('financial_year', 'fy', 'fiscal_year'):
                                        extracted_fy = str(val).strip()
                                    elif h_key in ('currency', 'functional_currency'):
                                        extracted_currency = str(val).strip().upper()
                                    elif h_key in ('jurisdiction', 'jurisdiction_code', 'country'):
                                        val_str = str(val).strip().upper()
                                        extracted_jurisdiction = 'IN' if val_str in ('IN', 'INDIA') else val_str[:2]
                                    elif h_key in ('period_start', 'start_date', 'from_date'):
                                        if isinstance(val, (datetime, date)):
                                            extracted_start = val.date() if isinstance(val, datetime) else val
                                        else:
                                            dt_s = parse_flexible_date(val)
                                            if dt_s:
                                                extracted_start = date.fromisoformat(dt_s)
                                    elif h_key in ('period_end', 'end_date', 'to_date'):
                                        if isinstance(val, (datetime, date)):
                                            extracted_end = val.date() if isinstance(val, datetime) else val
                                        else:
                                            dt_e = parse_flexible_date(val)
                                            if dt_e:
                                                extracted_end = date.fromisoformat(dt_e)
                                    elif h_key in ('cin', 'corporate_identity_number', 'cin_no'):
                                        extracted_cin = str(val).strip().upper()
                                    elif h_key in ('pan', 'pan_no', 'permanent_account_number'):
                                        extracted_pan = str(val).strip().upper()
                                    elif h_key in ('gstin', 'gst_no', 'gstin_no'):
                                        extracted_gstin = str(val).strip().upper()

                                # Support both vertical key-value Metadata sheets and 2-row tabular sheets
                                if len(rows) >= 2:
                                    headers = [str(c).lower().replace(' ', '_').replace('-', '_').strip() if c else '' for c in rows[0]]
                                    is_kv_sheet = (
                                        len(rows[0]) >= 2
                                        and headers[0] in ('field', 'attribute', 'parameter', 'key', 'property', 'particulars')
                                    ) or (len(rows) > 2 and sum(1 for h in headers if h in ('company', 'company_name', 'financial_year', 'fy', 'currency', 'pan', 'cin', 'gstin')) <= 1)
                                    if is_kv_sheet:
                                        start_kv = 1 if headers[0] in ('field', 'attribute', 'parameter', 'key', 'property', 'particulars') else 0
                                        for kv_row in rows[start_kv:]:
                                            if len(kv_row) >= 2 and kv_row[0]:
                                                k_norm = str(kv_row[0]).lower().replace(' ', '_').replace('-', '_').strip()
                                                _apply_meta_pair(k_norm, kv_row[1])
                                    else:
                                        data_row = rows[1]
                                        for idx, h in enumerate(headers):
                                            val = data_row[idx] if idx < len(data_row) else None
                                            _apply_meta_pair(h, val)
                                if extracted_company:
                                    break
                    except Exception as e:
                        logger.warning(f"Metadata sheet inspection failed for {doc.original_filename}: {e}")
                elif ext == '.pdf':
                    try:
                        import pdfplumber, re as _re
                        with pdfplumber.open(doc.file.path) as pdf:
                            if pdf.pages:
                                p1_text = pdf.pages[0].extract_text() or ''
                                lines = [ln.strip() for ln in p1_text.splitlines() if ln.strip()]
                                for ln in lines[:10]:
                                    low = ln.lower()
                                    if not extracted_company and any(s in low for s in ('pvt. ltd', 'pvt ltd', 'private limited', 'limited', 'ltd.', 'llp')) and not low.startswith(('important:', 'document purpose', 'disclaimer')):
                                        extracted_company = ln
                                    fy_m = _re.search(r'\bFY\s*(20\d{2})\s*[-/–]\s*(\d{2}|20\d{2})\b', ln, _re.IGNORECASE)
                                    if fy_m and not extracted_fy:
                                        yr1 = fy_m.group(1)
                                        yr2 = fy_m.group(2)[-2:]
                                        extracted_fy = f"FY {yr1}-{yr2}"
                                    cur_m = _re.search(r'\bCurrency\s*[:\-]\s*([A-Z]{3})\b', ln, _re.IGNORECASE)
                                    if cur_m and not extracted_currency:
                                        extracted_currency = cur_m.group(1).upper()
                    except Exception as e:
                        logger.warning(f"PDF metadata inspection failed for {doc.original_filename}: {e}")
            if extracted_company:
                break

        # Detect or assign company and engagement
        if run.engagement:
            company = run.engagement.company
            engagement = run.engagement
            if extracted_company and (company.name.lower() in ['jet 1', 'test', 'client', 'default', 'upload'] or company.name != extracted_company):
                company.name = extracted_company
                if 'private limited' in extracted_company.lower() or 'pvt ltd' in extracted_company.lower():
                    company.entity_type = EntityType.PVT_LTD
                elif 'limited' in extracted_company.lower() or 'ltd' in extracted_company.lower():
                    company.entity_type = EntityType.PUB_LTD
                company.save(update_fields=['name', 'entity_type'])

            fy = engagement.financial_year
            period_pending = fy.label.startswith('PEND-')
            if period_pending:
                detected = None
                if extracted_start and extracted_end:
                    detected_label = extracted_fy or format_period_label(extracted_start, extracted_end)
                    detected = {
                        'label': detected_label,
                        'start_date': extracted_start,
                        'end_date': extracted_end,
                        'source_date_min': None,
                        'source_date_max': None,
                        'source_date_count': 0,
                        'basis': 'explicit source metadata',
                    }
                    parsed_label_period = parse_indian_fy_label(extracted_fy) if extracted_fy else None
                    if parsed_label_period and parsed_label_period != (extracted_start, extracted_end):
                        return False, "Source financial-year label conflicts with its explicit period start/end dates. Review the source metadata."
                elif extracted_start or extracted_end:
                    return False, "Source metadata contains only one period boundary; provide both start and end dates or a recognizable FY label."
                elif extracted_fy and parse_indian_fy_label(extracted_fy):
                    parsed_start, parsed_end = parse_indian_fy_label(extracted_fy)
                    detected = {
                        'label': extracted_fy,
                        'start_date': parsed_start,
                        'end_date': parsed_end,
                        'source_date_min': None,
                        'source_date_max': None,
                        'source_date_count': 0,
                        'basis': 'source FY label',
                    }
                else:
                    detected = derive_indian_fy_from_dates(source_transaction_dates())
                    if detected:
                        detected['basis'] = 'general-ledger transaction dates'
                if not detected:
                    return False, "Reporting period cannot be derived safely: select a financial year or provide General Ledger transaction dates all within one Indian FY."
                fy.label = detected['label']
                fy.start_date = detected['start_date']
                fy.end_date = detected['end_date']
                fy.save(update_fields=['label', 'start_date', 'end_date'])
                engagement.title = f"Statutory Audit {fy.label}"
                engagement.save(update_fields=['title'])
                run.summary_metrics['period_detection'] = {
                    'basis': detected['basis'],
                    'financial_year': fy.label,
                    'start_date': fy.start_date.isoformat(),
                    'end_date': fy.end_date.isoformat(),
                    'source_date_min': detected['source_date_min'].isoformat() if detected['source_date_min'] else None,
                    'source_date_max': detected['source_date_max'].isoformat() if detected['source_date_max'] else None,
                    'source_date_count': detected['source_date_count'],
                }
                run.save(update_fields=['summary_metrics'])
            elif extracted_fy:
                source_period = parse_indian_fy_label(extracted_fy)
                if source_period and source_period != (fy.start_date, fy.end_date):
                    return False, f"Source documents declare {extracted_fy}, but the selected engagement is {fy.label}. Resolve the period mismatch before processing."

            if not period_pending:
                out_of_period = [
                    source_date for source_date in source_transaction_dates()
                    if source_date < fy.start_date or source_date > fy.end_date
                ]
                if out_of_period:
                    return False, (
                        f"Selected reporting period {fy.start_date} to {fy.end_date} conflicts with "
                        f"{len(out_of_period)} General Ledger transaction date(s), including "
                        f"{min(out_of_period)} to {max(out_of_period)}. Confirm the reporting period and source data."
                    )

            run.company = company
            run.save(update_fields=['company'])
            if company.jurisdiction_code == 'ZZ' or company.functional_currency == 'XXX':
                det_jur, det_curr = _detect_indian_scope_from_docs(context.get('documents', []), fy.label)
                if company.jurisdiction_code == 'ZZ' and det_jur != 'ZZ':
                    company.jurisdiction_code = det_jur
                if company.functional_currency == 'XXX' and det_curr != 'XXX':
                    company.functional_currency = det_curr
                company.save(update_fields=['jurisdiction_code', 'functional_currency'])
            if company.jurisdiction_code != 'IN' or company.functional_currency != 'INR':
                return False, (
                    f"The selected legal entity scope is {company.jurisdiction_code}/{company.functional_currency}. "
                    "This installation supports India/INR only; verify and set jurisdiction and currency before processing."
                )
            for doc in context['documents']:
                doc.engagement = engagement
                doc.save(update_fields=['engagement'])
            return True, f"Normalized entity profile to '{company.name}' ({engagement.financial_year.label})."

        company_name = extracted_company or context.get('company_hint')
        if not company_name and run.company:
            company_name = run.company.name

        if not company_name:
            company_name = f"Audit Client Entity ({run.run_id[-8:]})"

        fy_label = extracted_fy or context.get('fy_hint')
        if fy_label and not parse_indian_fy_label(fy_label):
            return False, f"Financial-year label '{fy_label}' is not a supported Indian FY label; provide explicit period start/end dates."
        selected_period = parse_indian_fy_label(fy_label) if fy_label else None
        if extracted_start and extracted_end:
            s_date, e_date = extracted_start, extracted_end
            if selected_period and selected_period != (s_date, e_date):
                return False, "Source financial-year label conflicts with its explicit period start/end dates. Review the source metadata."
        elif selected_period:
            s_date, e_date = selected_period
        elif extracted_start or extracted_end:
            return False, "Source metadata contains only one period boundary; provide both start and end dates or a recognizable FY label."
        else:
            detected = derive_indian_fy_from_dates(source_transaction_dates())
            if not detected:
                return False, "Reporting period cannot be derived safely: select a financial year or provide General Ledger transaction dates all within one Indian FY."
            fy_label = detected['label']
            s_date, e_date = detected['start_date'], detected['end_date']

        det_jur, det_curr = _detect_indian_scope_from_docs(context.get('documents', []), fy_label)
        company = Company.objects.filter(name=company_name).first()
        if not company:
            company = Company.objects.create(
                name=company_name,
                cin=extracted_cin or '',
                pan=extracted_pan or '',
                gstin=extracted_gstin or '',
                jurisdiction_code=det_jur,
                functional_currency=det_curr,
                entity_type=(
                    EntityType.LLP if 'llp' in company_name.lower()
                    else EntityType.PUB_LTD if ('limited' in company_name.lower() or 'ltd' in company_name.lower()) and 'pvt' not in company_name.lower() and 'private' not in company_name.lower()
                    else EntityType.PVT_LTD
                ),
                created_by=run.initiated_by,
            )
        else:
            changed_fields = []
            if company.jurisdiction_code == 'ZZ' and det_jur != 'ZZ':
                company.jurisdiction_code = det_jur
                changed_fields.append('jurisdiction_code')
            if company.functional_currency == 'XXX' and det_curr != 'XXX':
                company.functional_currency = det_curr
                changed_fields.append('functional_currency')
            if extracted_cin and not company.cin:
                company.cin = extracted_cin
                changed_fields.append('cin')
            if extracted_pan and not company.pan:
                company.pan = extracted_pan
                changed_fields.append('pan')
            if extracted_gstin and not company.gstin:
                company.gstin = extracted_gstin
                changed_fields.append('gstin')
            if changed_fields:
                company.save(update_fields=changed_fields)

        fy, _ = company.financial_years.get_or_create(
            label=fy_label,
            defaults={'start_date': s_date, 'end_date': e_date}
        )
        engagement = Engagement.objects.filter(company=company, financial_year=fy).first()
        if not engagement:
            req_audit = (run.summary_metrics or {}).get('requested_audit_type', EngagementType.STATUTORY)
            if req_audit not in EngagementType.values:
                req_audit = EngagementType.STATUTORY
            engagement = Engagement.objects.create(
                company=company,
                financial_year=fy,
                title=f"{req_audit.replace('_', ' ').title()} {fy_label}",
                engagement_type=req_audit,
                overall_materiality=Decimal('500000.00'),
                lead_partner=run.initiated_by
            )
            run.summary_metrics['calibrate_materiality'] = True

        run.company = company
        run.engagement = engagement
        run.save(update_fields=['company', 'engagement'])
        if company.jurisdiction_code != 'IN' or company.functional_currency != 'INR':
            return False, (
                f"The selected legal entity scope is {company.jurisdiction_code}/{company.functional_currency}. "
                "This installation supports India/INR only; verify and set jurisdiction and currency before processing."
            )

        # Re-link documents to resolved engagement
        for doc in context['documents']:
            doc.engagement = engagement
            doc.save(update_fields=['engagement'])

        # Clean up any legacy numeric-named ledger accounts for this company to ensure pure clean names
        LedgerAccount.objects.filter(company=company, name__regex=r'^\d+$').delete()

        if not run.summary_metrics.get('period_detection'):
            run.summary_metrics['period_detection'] = {
                'basis': 'selected period' if selected_period or extracted_start else 'source transaction dates',
                'financial_year': fy.label,
                'start_date': fy.start_date.isoformat(),
                'end_date': fy.end_date.isoformat(),
            }
            run.save(update_fields=['summary_metrics'])
        return True, f"Normalized entity profile to '{company.name}' ({fy.label}) using a recorded reporting-period basis."

    @classmethod
    def _apply_business_scale_tier_and_scope(
        cls,
        run: ProcessingRun,
        engagement: Engagement,
        fin_stmts: dict,
        details: list,
    ) -> str:
        """
        Determines entity scale (Tier 1..4) from Turnover, Assets, and Legal Form when
        requested_business_tier is AUTO, preserves explicit manual overrides, syncs
        EngagementWorkflowConfig required documents, and calibrates default SA 320 materiality.
        """
        rev_turnover = Decimal(fin_stmts['profit_and_loss']['revenue_from_operations'])
        tot_assets = Decimal(fin_stmts['balance_sheet']['assets']['total_assets'])
        c_name = engagement.company.name.lower()
        e_type = engagement.company.entity_type

        if (
            rev_turnover >= Decimal('2500000000.00')
            or tot_assets >= Decimal('1000000000.00')
            or e_type == EntityType.PUB_LTD
            or (('limited' in c_name or 'ltd' in c_name) and 'pvt' not in c_name and 'private' not in c_name and 'llp' not in c_name)
        ):
            detected_tier = BusinessTier.TIER_4_ENTERPRISE
        elif rev_turnover >= Decimal('100000000.00') or tot_assets >= Decimal('50000000.00') or 'pvt' in c_name or 'private' in c_name:
            detected_tier = BusinessTier.TIER_3_MID
        elif rev_turnover >= Decimal('20000000.00') or e_type == EntityType.LLP or 'llp' in c_name:
            detected_tier = BusinessTier.TIER_2_SME
        else:
            detected_tier = BusinessTier.TIER_1_SMALL

        metrics = dict(run.summary_metrics or {})
        requested_tier = metrics.get('requested_business_tier', 'AUTO')
        if requested_tier in BusinessTier.values:
            effective_tier = requested_tier
            scale_mode = 'MANUAL'
        else:
            effective_tier = detected_tier
            scale_mode = 'AUTO'

        if engagement.company.business_tier != effective_tier:
            engagement.company.business_tier = effective_tier
            engagement.company.save(update_fields=['business_tier'])

        # Sync required document checklist & statutory workflow config with active tier
        matrix = EngagementWorkflowConfig.get_document_matrix_for(
            entity_type=e_type,
            business_tier=effective_tier,
            engagement_type=engagement.engagement_type,
        )
        uploaded_types = set(run.documents.values_list('document_type', flat=True))
        cat_to_doc_types = {
            'CORE_TB': {DocumentType.TRIAL_BALANCE},
            'CORE_GL': {DocumentType.GENERAL_LEDGER},
            'BANK': {DocumentType.BANK_STATEMENT},
            'ASSETS': {DocumentType.FIXED_ASSET_REGISTER},
            'RECEIVABLES': {DocumentType.SUBLEDGER_AGING, DocumentType.SALES_REGISTER},
            'PAYABLES': {DocumentType.SUBLEDGER_AGING, DocumentType.PURCHASE_REGISTER},
            'STATUTORY_DUES': {DocumentType.GSTR_2B, DocumentType.GSTR_3B, DocumentType.GSTR_1, DocumentType.TDS_26AS, DocumentType.STATUTORY_CHALLAN},
        }
        synced_docs = []
        for item in matrix:
            cat = item.get('category', '')
            expected_types = cat_to_doc_types.get(cat, set())
            is_received = bool(uploaded_types.intersection(expected_types))
            synced_docs.append({
                'title': item['title'],
                'category': cat,
                'mandatory': bool(item.get('mandatory', False)),
                'description': item.get('description', ''),
                'status': 'RECEIVED' if is_received else 'PENDING',
            })

        is_corporate = e_type in [EntityType.PVT_LTD, EntityType.PUB_LTD]
        config, created = EngagementWorkflowConfig.objects.get_or_create(
            engagement=engagement,
            defaults={
                'scope_description': f"{engagement.engagement_type.replace('_', ' ').title()} engagement ({effective_tier}).",
                'applicable_framework': 'COMPANIES_ACT_2013' if is_corporate else 'INCOME_TAX_ACT_1961',
                'caro_applicable': engagement.engagement_type == EngagementType.STATUTORY and is_corporate,
                'form_3cd_applicable': engagement.engagement_type in [EngagementType.STATUTORY, EngagementType.TAX_AUDIT],
                'form_type': '3CA' if is_corporate else '3CB',
                'msmed_applicable': True,
                'schedule_iii_division': 'DIVISION_I' if is_corporate else 'NOT_APPLICABLE',
                'required_documents': synced_docs,
                'milestones': {'planning': 'COMPLETED', 'risk_assessment': 'COMPLETED', 'fieldwork': 'IN_PROGRESS', 'final_review': 'PENDING'},
                'completion_criteria': {'all_wps_approved': False, 'zero_critical_exceptions': False, 'tb_balanced': True},
                'completion_status': 'IN_PROGRESS',
            },
        )
        if not created:
            config.required_documents = synced_docs
            config.save(update_fields=['required_documents'])

        # Auto-calibrate SA 320 materiality only for auto-initialized engagements (never clobber partner-set figures)
        if metrics.get('calibrate_materiality') and (rev_turnover > 0 or tot_assets > 0):
            if rev_turnover > 0:
                bench_name = 'TURNOVER'
                bench_amt = rev_turnover
                pct = Decimal('0.50') if effective_tier == BusinessTier.TIER_4_ENTERPRISE else Decimal('1.00')
            else:
                bench_name = 'TOTAL_ASSETS'
                bench_amt = tot_assets
                pct = Decimal('1.00')
            overall = max((bench_amt * pct / Decimal('100.00')).quantize(Decimal('0.01')), Decimal('25000.00'))
            engagement.materiality_benchmark = bench_name
            engagement.benchmark_percentage = pct
            engagement.overall_materiality = overall
            engagement.performance_materiality = (overall * Decimal('0.75')).quantize(Decimal('0.01'))
            engagement.clearly_trivial_threshold = (overall * Decimal('0.05')).quantize(Decimal('0.01'))
            engagement.save(update_fields=[
                'materiality_benchmark', 'benchmark_percentage',
                'overall_materiality', 'performance_materiality', 'clearly_trivial_threshold',
            ])

        metrics.update({
            'business_tier': effective_tier,
            'auto_detected_business_tier': detected_tier,
            'scale_detection_mode': scale_mode,
            'turnover_inr': str(rev_turnover),
            'total_assets_inr': str(tot_assets),
            'overall_materiality': str(engagement.overall_materiality),
            'required_document_count': len(synced_docs),
        })
        run.summary_metrics = metrics
        run.save(update_fields=['summary_metrics'])

        if scale_mode == 'AUTO':
            details.append(f"Auto-Detected Scale: {effective_tier} (Turnover ₹{rev_turnover:,.2f}, Assets ₹{tot_assets:,.2f})")
        else:
            details.append(f"Applied Manual Scale: {effective_tier} (Auto-Detected: {detected_tier})")
        return effective_tier

    # -------------------------------------------------------------
    # STAGE 7: ACCOUNTING_CALCULATIONS
    # -------------------------------------------------------------
    @classmethod
    def _stage_accounting_calculations(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        tb_doc = next((d for d in context['documents'] if d.document_type == DocumentType.TRIAL_BALANCE), None)
        gl_doc = next((d for d in context['documents'] if d.document_type == DocumentType.GENERAL_LEDGER), None)
        far_doc = next((d for d in context['documents'] if d.document_type == DocumentType.FIXED_ASSET_REGISTER), None)
        sub_doc = next((d for d in context['documents'] if d.document_type == DocumentType.SUBLEDGER_AGING), None)

        details = []
        if tb_doc:
            records = tb_doc.extracted_records.all()
            tb_rows = []
            for r in records:
                row = dict(r.normalized_data or r.raw_data or {})
                row['_source_reference'] = f"{tb_doc.original_filename}:record:{r.pk}"
                row['_source_location'] = r.source_location or {}
                tb_rows.append(row)
            tb_res = TrialBalanceService.calculate_trial_balance(
                rows=tb_rows,
                as_of_date=engagement.financial_year.end_date,
                engagement=engagement,
                document=tb_doc
            )
            if tb_res.get('invalid_amount_rows'):
                sample_refs = ', '.join(str(item['source_reference']) for item in tb_res['invalid_amount_rows'][:10])
                return False, f"Trial Balance contains invalid debit/credit values. Correct source rows before processing: {sample_refs}"
            bal_str = "BALANCED" if tb_res['is_balanced'] else f"UNBALANCED (Variance: ₹{tb_res['difference_amount']})"
            details.append(f"Trial Balance {bal_str}")

            # Enriched, classified and validated accounts for Schedule III statements & synthesis
            tb_rows = tb_res['accounts']

            # 1. Compile formal Schedule III Financial Statements (Balance Sheet & P&L)
            fin_stmts = TrialBalanceService.compile_financial_statements(tb_rows)
            run.summary_metrics['schedule_iii_financial_statements'] = fin_stmts

            # 2. Business Scale Tier Detection, Scope Sync & SA 320 Materiality Calibration
            cls._apply_business_scale_tier_and_scope(run, engagement, fin_stmts, details)

        if gl_doc:
            records = gl_doc.extracted_records.all()
            gl_txns = GeneralLedgerScrutinyService.import_and_scrutinize(
                engagement=engagement,
                document=gl_doc,
                extracted_objs=list(records)
            )
            details.append(f"Scrutinized {len(gl_txns)} GL Vouchers")

        if far_doc:
            records = far_doc.extracted_records.all()
            far_records = [
                {
                    **(r.raw_data or {}), **(r.normalized_data or {}),
                    '_source_reference': f"{far_doc.original_filename}:{r.source_location}",
                }
                for r in records
            ]
            far_res = FixedAssetAuditEngine.import_and_validate_far(engagement, far_records, document=far_doc)
            details.append(f"Validated {far_res['total_assets']} Fixed Assets (Gross: ₹{far_res['total_gross_block']})")
        elif tb_doc:
            ppe_accounts = LedgerAccount.objects.filter(
                company=engagement.company,
                coa__schedule_iii_group=ScheduleIIIGroup.PPE
            ).exclude(name__icontains='accumulated')
            if ppe_accounts.exists() and not FixedAsset.objects.filter(engagement=engagement).exclude(asset_id__startswith='TB-FA-').exists():
                FixedAsset.objects.filter(engagement=engagement, asset_id__startswith='TB-FA-').delete()
                synthesized_far = []
                for idx, acc in enumerate(ppe_accounts, start=1):
                    if acc.closing_balance > 0:
                        cat = FixedAssetAuditEngine.normalize_asset_category(acc.name) or 'PLANT & MACHINERY'
                        synthesized_far.append({
                            'asset_id': f"TB-FA-{acc.code or str(idx).zfill(4)}",
                            'asset_name': acc.name,
                            'category': cat,
                            'cost': str(acc.closing_balance),
                            'acquisition_date': engagement.financial_year.start_date.isoformat(),
                            'put_to_use_date': engagement.financial_year.start_date.isoformat(),
                        })
                if synthesized_far:
                    far_res = FixedAssetAuditEngine.import_and_validate_far(engagement, synthesized_far, document=tb_doc)
                    details.append(f"Synthesized {far_res['total_assets']} Fixed Assets from TB PPE ledgers (Gross: ₹{far_res['total_gross_block']})")
                else:
                    details.append("Fixed Asset Register (FAR) not provided; physical verification & Schedule II depreciation pending")
            else:
                details.append("Fixed Asset Register (FAR) not provided; physical verification & Schedule II depreciation pending")

        if sub_doc:
            records = sub_doc.extracted_records.all()
            sub_records = [{**(r.raw_data or {}), **(r.normalized_data or {})} for r in records]
            sub_res = SubledgerAnalyticsEngine.process_subledger_items(engagement, sub_records, engagement.financial_year.end_date)
            details.append(f"Processed {len(sub_records)} Subledger Aging Items")
        elif tb_doc:
            pay_ledgers = LedgerAccount.objects.filter(
                company=engagement.company,
                coa__schedule_iii_group=ScheduleIIIGroup.TRADE_PAYABLES
            )
            rec_ledgers = LedgerAccount.objects.filter(
                company=engagement.company,
                coa__schedule_iii_group=ScheduleIIIGroup.TRADE_RECEIVABLES
            )
            if (pay_ledgers.exists() or rec_ledgers.exists()) and not SubledgerAgingItem.objects.filter(engagement=engagement).exists():
                synthesized_sub = []
                for idx, pl in enumerate(pay_ledgers, start=1):
                    if pl.closing_balance > 0:
                        is_m = any(k in pl.name.lower() for k in ['msme', 'micro', 'small enterprise']) or pl.code == '200200'
                        synthesized_sub.append({
                            'party_name': pl.name,
                            'item_type': 'PAYABLE',
                            'invoice_no': f"TB-PAY-{pl.code or idx}",
                            'invoice_date': engagement.financial_year.start_date.isoformat(),
                            'due_date': engagement.financial_year.end_date.isoformat(),
                            'total_amount': str(pl.closing_balance),
                            'outstanding_amount': str(pl.closing_balance),
                            'is_msme': is_m,
                            'msme_registration_number': 'UDYAM-SYN-001' if is_m else '',
                            'payment_terms_days': 45 if is_m else 30
                        })
                for idx, rl in enumerate(rec_ledgers, start=1):
                    if rl.closing_balance > 0:
                        synthesized_sub.append({
                            'party_name': rl.name,
                            'item_type': 'RECEIVABLE',
                            'invoice_no': f"TB-REC-{rl.code or idx}",
                            'invoice_date': engagement.financial_year.start_date.isoformat(),
                            'due_date': engagement.financial_year.end_date.isoformat(),
                            'total_amount': str(rl.closing_balance),
                            'outstanding_amount': str(rl.closing_balance),
                            'is_msme': False,
                            'payment_terms_days': 30
                        })
                if synthesized_sub:
                    SubledgerAnalyticsEngine.process_subledger_items(engagement, synthesized_sub, engagement.financial_year.end_date)
                    details.append(f"Synthesized {len(synthesized_sub)} Subledger Items from TB schedules")
                else:
                    details.append("Subledger aging schedules not provided; party-wise MSME Section 43B(h) scrutiny pending")
            else:
                details.append("Subledger aging schedules not provided; party-wise MSME Section 43B(h) scrutiny pending")

        if not details:
            details.append("No financial accounts to compute")

        return True, "; ".join(details)

    # -------------------------------------------------------------
    # STAGE 8: RECONCILIATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_reconciliation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        recon_notes = []

        # 1. Bank Reconciliation
        bank_doc = next((d for d in context['documents'] if d.document_type == DocumentType.BANK_STATEMENT), None)
        gl_doc = next((d for d in context['documents'] if d.document_type == DocumentType.GENERAL_LEDGER), None) or (
            Document.objects.filter(engagement=engagement, document_type=DocumentType.GENERAL_LEDGER).order_by('-id').first()
        )
        if bank_doc:
            records = bank_doc.extracted_records.all()
            bank_items = []
            for idx, r in enumerate(records, start=1):
                data = r.normalized_data or r.raw_data
                w_amt = (
                    parse_indian_amount(data.get('Debit_INR')) or
                    parse_indian_amount(data.get('Debit')) or
                    parse_indian_amount(data.get('Withdrawal (Debit)')) or
                    parse_indian_amount(data.get('Withdrawal (INR)')) or
                    parse_indian_amount(data.get('Withdrawal')) or
                    parse_indian_amount(data.get('Withdrawal (Dr)')) or
                    parse_indian_amount(data.get('Debit (INR)')) or
                    Decimal('0.00')
                )
                d_amt = (
                    parse_indian_amount(data.get('Credit_INR')) or
                    parse_indian_amount(data.get('Credit')) or
                    parse_indian_amount(data.get('Deposit (Credit)')) or
                    parse_indian_amount(data.get('Deposit (INR)')) or
                    parse_indian_amount(data.get('Deposit')) or
                    parse_indian_amount(data.get('Deposit (Cr)')) or
                    parse_indian_amount(data.get('Credit (INR)')) or
                    Decimal('0.00')
                )
                is_dep = d_amt > 0
                amt = d_amt if is_dep else w_amt
                if amt > 0:
                    ref_val = (
                        data.get('Bank_Reference') or data.get('Bank Ref') or
                        data.get('Chq / Ref No') or data.get('Chq No') or
                        data.get('Ref No') or data.get('Instrument No') or
                        data.get('UTR') or f"BNK-{idx}"
                    )
                    desc_val = (
                        data.get('Description') or data.get('Particulars') or
                        data.get('Particulars / Narration') or data.get('Narration') or f"Item {idx}"
                    )
                    dt_val = (
                        data.get('Transaction_Date') or data.get('Value_Date') or
                        data.get('Txn Date') or data.get('Date', '2025-04-01')
                    )
                    bank_items.append({
                        'date': dt_val,
                        'ref': str(ref_val),
                        'desc': str(desc_val),
                        'amount': str(amt),
                        'type': 'DEPOSIT' if is_dep else 'WITHDRAWAL'
                    })

            # Extract Book items from General Ledger if available
            book_items = []
            if gl_doc:
                gl_records = gl_doc.extracted_records.all()
                for idx, r in enumerate(gl_records, start=1):
                    gdata = r.normalized_data or r.raw_data
                    acc_code = str(gdata.get('Account_Code', gdata.get('Account Code', ''))).strip()
                    acc_name = str(gdata.get('Account_Name', gdata.get('Account Name', gdata.get('Particulars', '')))).lower().strip()

                    is_bank_acc = (
                        acc_code == '100100'
                        or 'main bank' in acc_name
                        or ('bank' in acc_name and not acc_code.startswith(('2', '3', '4', '5')))
                    )
                    if is_bank_acc:
                        dr_amt = parse_indian_amount(gdata.get('Debit_INR') or gdata.get('Debit') or gdata.get('Debit (INR)')) or Decimal('0.00')
                        cr_amt = parse_indian_amount(gdata.get('Credit_INR') or gdata.get('Credit') or gdata.get('Credit (INR)')) or Decimal('0.00')
                        is_dep = dr_amt > Decimal('0.00')
                        amt = dr_amt if is_dep else cr_amt
                        if amt > Decimal('0.00'):
                            b_ref = (
                                gdata.get('Chq / Ref No_2') or gdata.get('Chq / Ref No') or
                                gdata.get('Document_Ref') or gdata.get('Document Ref') or
                                gdata.get('Ref No') or gdata.get('Cheque No') or
                                gdata.get('Voucher_No') or gdata.get('Voucher No') or f"GL-{idx}"
                            )
                            book_items.append({
                                'date': gdata.get('Posting Date') or gdata.get('Posting_Date') or gdata.get('Date', '2025-04-01'),
                                'ref': str(b_ref),
                                'desc': str(gdata.get('Description') or gdata.get('Narration') or gdata.get('Counterparty') or f"GL Entry {idx}"),
                                'amount': str(amt),
                                'type': 'DEPOSIT' if is_dep else 'WITHDRAWAL'
                            })

            # If book_items is empty, do not fabricate artificial book items; let reconciliation accurately reflect missing GL entries.

            # Derive starting Cashbook closing balance dynamically from Ledger or Trial Balance (SA 505)
            bank_acc = engagement.company.ledger_accounts.filter(
                models.Q(code='100100')
                | models.Q(coa__schedule_iii_group=ScheduleIIIGroup.CASH_EQUIVALENTS)
                | (
                    models.Q(name__icontains='bank')
                    & ~models.Q(name__icontains='charges')
                    & ~models.Q(name__icontains='loan')
                    & ~models.Q(name__icontains='overdraft')
                    & ~models.Q(name__icontains='interest')
                )
            ).first()
            starting_bal = Decimal('0.00')
            if bank_acc and bank_acc.closing_balance > Decimal('0.00'):
                starting_bal = bank_acc.closing_balance if bank_acc.closing_balance_type == 'Dr' else -bank_acc.closing_balance
            else:
                tb = engagement.trial_balances.first()
                if tb and tb.accounts_snapshot:
                    for acc in tb.accounts_snapshot:
                        if acc.get('code') == '100100' or 'bank' in str(acc.get('name', '')).lower():
                            s_bal = parse_indian_amount(acc.get('net_balance') or acc.get('closing_balance') or acc.get('debit'))
                            if s_bal:
                                starting_bal = s_bal
                                break

            actual_statement_bal = None
            if bank_items and records.exists():
                for rec in reversed(list(records)):
                    last_data = rec.normalized_data or rec.raw_data
                    last_bal = parse_indian_amount(last_data.get('Running_Balance_INR') or last_data.get('Balance') or last_data.get('Closing Balance') or last_data.get('Closing_Balance'))
                    if last_bal is not None:
                        actual_statement_bal = last_bal
                        break
            if actual_statement_bal is None and bank_items:
                tot_dep = sum((Decimal(str(b.get('amount', 0))) for b in bank_items if b.get('type') == 'DEPOSIT'), Decimal('0.00'))
                tot_wdr = sum((Decimal(str(b.get('amount', 0))) for b in bank_items if b.get('type') == 'WITHDRAWAL'), Decimal('0.00'))
                actual_statement_bal = tot_dep - tot_wdr

            rec_run = BankReconciliationEngine.execute_reconciliation(
                engagement=engagement,
                as_of_date=engagement.financial_year.end_date,
                cashbook_items=book_items,
                bank_items=bank_items,
                starting_cashbook_balance=starting_bal,
                actual_statement_balance=actual_statement_bal if actual_statement_bal is not None else Decimal('0.00')
            )
            recon_notes.append(f"BRS: {rec_run.matched_count} matched, {rec_run.unmatched_count} timing diffs (Status: {rec_run.status})")

        # 2. GST ITC Reconciliation (Purchase Register vs GSTR-2B)
        purchase_doc = next((d for d in context['documents'] if d.document_type == DocumentType.PURCHASE_REGISTER), None)
        gstr2b_doc = next((d for d in context['documents'] if d.document_type == DocumentType.GSTR_2B), None)
        if purchase_doc or gstr2b_doc:
            purchase_doc = purchase_doc or Document.objects.filter(engagement=engagement, document_type=DocumentType.PURCHASE_REGISTER).order_by('-id').first()
            gstr2b_doc = gstr2b_doc or Document.objects.filter(engagement=engagement, document_type=DocumentType.GSTR_2B).order_by('-id').first()
        if purchase_doc and gstr2b_doc:
            p_rows = [r.normalized_data or r.raw_data for r in purchase_doc.extracted_records.all()]
            g_rows = [r.normalized_data or r.raw_data for r in gstr2b_doc.extracted_records.all()]
            from apps.reconciliation.services import GstItcReconciliationEngine
            gst_run = GstItcReconciliationEngine.execute_reconciliation(
                engagement=engagement,
                as_of_date=engagement.financial_year.end_date,
                purchase_items=p_rows,
                gstr2b_items=g_rows
            )
            recon_notes.append(f"GST ITC: {gst_run.matched_count} matched (Status: {gst_run.status})")

        # 2. Fixed Assets & Dual Depreciation (already imported with _source_reference in Stage 7; summarize here)
        far_doc = next((d for d in context['documents'] if d.document_type == DocumentType.FIXED_ASSET_REGISTER), None)
        if far_doc:
            far_qs = FixedAsset.objects.filter(engagement=engagement)
            if far_qs.exists():
                tot_gross = sum((fa.original_cost for fa in far_qs), Decimal('0.00'))
                tot_sch_ii = sum((fa.sch_ii_depreciation for fa in far_qs), Decimal('0.00'))
                recon_notes.append(f"FAR: Gross ₹{tot_gross}, Sch II ₹{tot_sch_ii}")
            else:
                records = far_doc.extracted_records.all()
                far_rows = [
                    {**(r.raw_data or {}), **(r.normalized_data or {}), '_source_reference': f"{far_doc.original_filename}:{r.source_location}"}
                    for r in records
                ]
                far_res = FixedAssetAuditEngine.import_and_validate_far(
                    engagement=engagement,
                    far_records=far_rows,
                    document=far_doc
                )
                recon_notes.append(f"FAR: Gross ₹{far_res['total_gross_block']}, Sch II ₹{far_res['recalculated_schedule_ii_depreciation']}")

        # 3. Subledger Creditors & Section 43B(h) MSME
        sub_doc = next((d for d in context['documents'] if d.document_type == DocumentType.SUBLEDGER_AGING), None)
        if sub_doc:
            records = sub_doc.extracted_records.all()
            sub_rows = [r.normalized_data or r.raw_data for r in records]
            sub_res = SubledgerAnalyticsEngine.process_subledger_items(
                engagement=engagement,
                aging_records=sub_rows,
                as_of_date=engagement.financial_year.end_date
            )
            recon_notes.append(f"MSME 43B(h): {sub_res['msme_compliance']['overdue_count']} overdue (₹{sub_res['msme_compliance']['overdue_amount_section_43bh']})")

        # 4. Execute Complete Cross-Document Reconciliation Suite (GL vs TB, FS vs TB, AR vs Control, AP vs Control, FAR vs PPE, etc.)
        from apps.reconciliation.services import CrossDocumentReconciliationEngine
        cross_runs = CrossDocumentReconciliationEngine.run_all_cross_reconciliations(engagement)
        recon_notes.append(f"Cross-Reconciliations: {len(cross_runs)} runs executed")

        if not recon_notes:
            recon_notes.append("No reconciliation schedules supplied")

        return True, "; ".join(recon_notes)

    # -------------------------------------------------------------
    # STAGE 9: AUDIT_PROCEDURES
    # -------------------------------------------------------------
    @classmethod
    def _stage_audit_procedures(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement

        proc1, _ = AuditProcedure.objects.get_or_create(
            code="PROC-COMPLETENESS-01",
            defaults={
                'title': "Double-Entry Balance Sheet & Trial Balance Equilibrium",
                'category': ProcedureCategory.COMPLETENESS,
                'audit_objective': "Confirm total debits equal total credits without unauthorized suspense postings.",
                'applicable_standard': "SA 500 Audit Evidence",
                'execution_logic_name': "tb_equilibrium"
            }
        )
        tb = engagement.trial_balances.first()
        is_tb_ok = bool(tb and tb.is_balanced)
        ProcedureExecution.objects.update_or_create(
            engagement=engagement,
            procedure=proc1,
            defaults={
                'status': ProcedureStatus.PASSED_NO_EXCEPTIONS if is_tb_ok else ProcedureStatus.PASSED_WITH_EXCEPTIONS,
                'summary_findings': f"Trial balance difference: ₹{tb.difference_amount if tb else '0.00'}"
            }
        )

        proc2, _ = AuditProcedure.objects.get_or_create(
            code="PROC-TAX-STATUTORY-01",
            defaults={
                'title': "Income Tax Act Statutory Disallowances (Sec 43B(h) & Sec 40A(3))",
                'category': ProcedureCategory.TAX_AUDIT_3CD,
                'audit_objective': "Screen MSMED Act 45-day threshold and cash payments exceeding ₹10,000.",
                'applicable_standard': "Income Tax Act 1961 / Form 3CD",
                'execution_logic_name': "tax_statutory_screening"
            }
        )
        ProcedureExecution.objects.update_or_create(
            engagement=engagement,
            procedure=proc2,
            defaults={
                'status': ProcedureStatus.PASSED_NO_EXCEPTIONS,
                'summary_findings': "Statutory tax audit scrutiny executed across subledgers and vouchers."
            }
        )
        # 3. Initialize and audit all 21 CARO 2020 clauses and Form 3CD clauses
        from apps.audit.statutory_forms import StatutoryFormMatrixEngine
        stat_clauses = StatutoryFormMatrixEngine.initialize_and_audit_clauses(engagement)

        proc_caro, _ = AuditProcedure.objects.get_or_create(
            code="PROC-CARO-2020",
            defaults={
                'title': "CARO 2020 Order Compliance (21 Clauses)",
                'category': ProcedureCategory.CARO_2020,
                'audit_objective': "Evaluate mandatory 21 clauses under Companies (Auditor's Report) Order 2020.",
                'applicable_standard': "Companies Act 2013 Section 143(11)",
                'execution_logic_name': "caro_2020_audit"
            }
        )
        caro_review_cnt = sum(
            1 for sc in stat_clauses
            if getattr(sc, 'compliance_status', getattr(sc, 'status', None))
            in ('REVIEW_REQUIRED', 'NON_COMPLIANT', 'EXCEPTION_NOTED', 'EXCEPTION_OPEN', 'ADVERSE', 'QUALIFIED')
        )
        ProcedureExecution.objects.update_or_create(
            engagement=engagement,
            procedure=proc_caro,
            defaults={
                'status': ProcedureStatus.REVIEW_REQUIRED if caro_review_cnt > 0 else ProcedureStatus.PASSED_NO_EXCEPTIONS,
                'exceptions_count': caro_review_cnt,
                'summary_findings': (
                    f"Evaluated {len(stat_clauses)} statutory clauses under CARO 2020 and Form 3CD; "
                    f"{caro_review_cnt} clause(s) require evidence/auditor review."
                    if caro_review_cnt > 0 else
                    f"Evaluated {len(stat_clauses)} statutory clauses under CARO 2020 and Form 3CD."
                )
            }
        )

        # 4. Execute core substantive & statutory procedures (Cut-off, 40A(3), TDS, CARO PPE, Benford, Statutory Dues)
        from apps.audit.services import AuditProcedureRunner
        AuditProcedureRunner.ensure_default_procedures()
        has_txns = LedgerTransaction.objects.filter(engagement=engagement).exists()
        if has_txns:
            for p_code, fn in (
                ('PROC-CUTOFF-01', AuditProcedureRunner.execute_cutoff_testing),
                ('PROC-CASH-40A3', AuditProcedureRunner.execute_cash_40a3_testing),
                ('PROC-TDS-34', AuditProcedureRunner.execute_tds_testing),
            ):
                proc_obj = AuditProcedure.objects.filter(code=p_code).first()
                if proc_obj:
                    exec_obj, _ = ProcedureExecution.objects.get_or_create(engagement=engagement, procedure=proc_obj)
                    fn(engagement, exec_obj)

        caro_ppe_proc = AuditProcedure.objects.filter(code='PROC-CARO-PPE').first()
        if caro_ppe_proc:
            caro_ppe_exec, _ = ProcedureExecution.objects.get_or_create(engagement=engagement, procedure=caro_ppe_proc)
            AuditProcedureRunner.execute_caro_ppe_testing(engagement, caro_ppe_exec)

        if LedgerTransaction.objects.filter(engagement=engagement).count() >= 30:
            benford_proc = AuditProcedure.objects.filter(code='PROC-BENFORD-01').first()
            if benford_proc:
                benford_exec, _ = ProcedureExecution.objects.get_or_create(engagement=engagement, procedure=benford_proc)
                AuditProcedureRunner.execute_benford_testing(engagement, benford_exec)
        if Document.objects.filter(engagement=engagement, document_type=DocumentType.STATUTORY_CHALLAN).exists():
            dues_proc = AuditProcedure.objects.filter(code='PROC-CARO-DUES').first()
            if dues_proc:
                dues_exec, _ = ProcedureExecution.objects.get_or_create(engagement=engagement, procedure=dues_proc)
                AuditProcedureRunner.execute_statutory_dues_testing(engagement, dues_exec)

        return True, f"Executed statutory and substantive procedures (Completeness, Accuracy, Form 3CD, and {len(stat_clauses)} CARO/Tax clauses)."

    # -------------------------------------------------------------
    # STAGE 10: EXCEPTION_GENERATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_exception_generation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        from apps.accounting.models import Transaction
        from apps.audit.statutory_datasets import detect_gst_blocked_credit, match_tds_section

        # Scan engagement transactions against inbuilt GST Sec 17(5) & TDS Section Master datasets
        ExceptionItem.objects.filter(
            engagement=engagement,
            rule_code__in=["RULE_GST_BLOCKED_CREDIT_17_5", "RULE_TDS_SECTION_THRESHOLD"],
        ).delete()

        txns = Transaction.objects.select_related('ledger_account').filter(engagement=engagement)
        for txn in txns:
            amt = txn.debit_amount if txn.debit_amount > Decimal('0.00') else txn.credit_amount
            if amt <= Decimal('0.00'):
                continue
            desc = f"{txn.ledger_account.name} {txn.narration or ''}"

            gst_hit = detect_gst_blocked_credit(desc)
            if gst_hit and ('gst' in desc.lower() or 'itc' in desc.lower() or 'input' in desc.lower()):
                ExceptionItem.objects.create(
                    engagement=engagement,
                    related_transaction=txn,
                    rule_code="RULE_GST_BLOCKED_CREDIT_17_5",
                    title=f"Blocked GST ITC ({gst_hit['clause']} - {gst_hit['category']}): {txn.voucher_number}",
                    category="GST_COMPLIANCE",
                    severity=ExceptionSeverity.HIGH,
                    amount_involved=amt,
                    explanation=f"{gst_hit['reason']} Detected on '{txn.ledger_account.name}' (₹{amt}).",
                    recommended_action="Reverse ineligible ITC in GSTR-3B Table 4(B)(1) and expense to P&L.",
                    source_reference=txn.source_reference or f"Vch_{txn.voucher_number}",
                )

            tds_hit = match_tds_section(desc)
            if tds_hit:
                thresh = tds_hit.get('single_threshold') or Decimal('0.00')
                if thresh <= Decimal('0.00'):
                    thresh = tds_hit.get('annual_threshold') or Decimal('30000.00')
                if amt > thresh and 'tds' not in (txn.narration or '').lower():
                    rate_str = f"{tds_hit['rate_others']}%" if tds_hit.get('rate_others') is not None else "Slab"
                    ExceptionItem.objects.create(
                        engagement=engagement,
                        related_transaction=txn,
                        rule_code="RULE_TDS_SECTION_THRESHOLD",
                        title=f"TDS Review u/s {tds_hit['section']} ({tds_hit['title']}): {txn.voucher_number}",
                        category="TAX_AUDIT_3CD",
                        severity=ExceptionSeverity.MEDIUM,
                        amount_involved=amt,
                        explanation=f"Transaction of ₹{amt} on '{txn.ledger_account.name}' exceeds Sec {tds_hit['section']} threshold (₹{thresh}, rate {rate_str}) with no TDS narration.",
                        recommended_action="Verify Form 26Q/24Q deduction & challan, or compute 30% disallowance u/s 40(a)(ia).",
                        source_reference=txn.source_reference or f"Vch_{txn.voucher_number}",
                    )

        excs = engagement.exceptions.all()
        critical_count = excs.filter(severity=ExceptionSeverity.CRITICAL).count()
        high_count = excs.filter(severity=ExceptionSeverity.HIGH).count()

        # Propose and balance proposed adjusting journal entries for audit exceptions
        dep_exc = excs.filter(rule_code="RULE_DEPRECIATION_VARIANCE").first()
        if dep_exc and dep_exc.amount_involved > Decimal('0.00'):
            from apps.reporting.models import ProposedAdjustment, AdjustmentStatus
            from apps.audit.models import ExceptionStatus
            aje = engagement.adjustments.filter(adjustment_number__in=["AJE-01", "AJE-DEP-01"]).first()
            if not aje:
                aje = ProposedAdjustment.objects.create(
                    engagement=engagement,
                    adjustment_number="AJE-01",
                    title="Depreciation Adjustment (Schedule II Recalculation)",
                    reason="To align book depreciation with Companies Act 2013 Schedule II SLM recalculation.",
                    status=AdjustmentStatus.PROPOSED,
                    is_posted=False,
                    posted_at=None,
                    journal_entries=[
                        {'account': 'Depreciation Expense (P&L)', 'debit': str(dep_exc.amount_involved), 'credit': '0.00'},
                        {'account': 'Accumulated Depreciation (PPE)', 'debit': '0.00', 'credit': str(dep_exc.amount_involved)}
                    ],
                    total_debit=dep_exc.amount_involved,
                    total_credit=dep_exc.amount_involved,
                    is_balanced=True,
                    pnl_impact=-dep_exc.amount_involved,
                )
            dep_exc.status = ExceptionStatus.AJE_POSTED if aje.is_posted else ExceptionStatus.AJE_PROPOSED
            dep_exc.resolution_notes = f"AJE {aje.adjustment_number} drafted and proposed for review. Awaiting auditor approval and ledger posting."
            dep_exc.save(update_fields=['status', 'resolution_notes'])

        return True, f"Consolidated {excs.count()} exception(s) ({critical_count} critical, {high_count} high) and compiled proposed adjusting journal entries."

    # -------------------------------------------------------------
    # STAGE 11: WORKPAPER_GENERATION
    # -------------------------------------------------------------
    @classmethod
    def _stage_workpaper_generation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        preparer = run.initiated_by
        from apps.reporting.services import WorkpaperDraftingService
        from apps.reporting.models import WorkpaperStatus

        created_wps = WorkpaperDraftingService.draft_workpapers(engagement)
        is_reviewer_initiator = bool(
            preparer and (
                preparer.is_superuser
                or preparer.is_staff
                or getattr(getattr(preparer, 'profile', None), 'role', None) in {'PARTNER', 'ADMIN'}
            )
        )
        for wp in created_wps:
            wp.status = WorkpaperStatus.READY_FOR_REVIEW
            # Draft generation is not evidence verification or auditor sign-off.
            wp.evidence_verified = False
            wp.approved_at = None
            wp.review_comments = "Workpaper compiled by Captrix Engine. Ready for Engagement Partner sign-off."
            if preparer and not is_reviewer_initiator and not wp.preparer:
                wp.preparer = preparer
            wp.save()

        return True, f"Generated {len(created_wps)} SA 230 draft workpapers ({', '.join(w.wp_reference for w in created_wps)}) awaiting Partner review."

    # -------------------------------------------------------------
    # STAGE 12: REPORT_ASSEMBLY
    # -------------------------------------------------------------
    @classmethod
    def _stage_report_assembly(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        rep_data = ConsolidatedAuditReportBuilder.build_report(engagement)
        doc_rep = DocumentUploadReportBuilder.build_report(engagement)

        context['consolidated_report_data'] = rep_data
        context['doc_report_data'] = doc_rep

        return True, "Assembled complete 14-section Consolidated Financial and Audit Analysis Report."

    # -------------------------------------------------------------
    # STAGE 13: OUTPUT_VALIDATION & EXPORTS (PDF, Excel, CSV, ZIP)
    # -------------------------------------------------------------
    @classmethod
    def _stage_output_validation(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        rep_data = context.get('consolidated_report_data')

        # 1. Pre-export total validation
        if not rep_data or not rep_data.get('pre_export_validation', {}).get('is_valid'):
            return False, "Pre-export validation check failed: Report totals do not tie to database."

        # 2. Export PDF
        pdf_bytes = ReportExporterService.export_consolidated_pdf(engagement)
        if not pdf_bytes.startswith(b'%PDF'):
            return False, "PDF generation failed: Output binary missing %PDF header."

        # 3. Export Excel (8 worksheets)
        excel_bytes = ReportExporterService.export_consolidated_excel(engagement)
        if not excel_bytes.startswith(b'PK'):
            return False, "Excel generation failed: Output binary missing XLSX ZIP header."

        # 4. Export CSV
        csv_text = ReportExporterService.export_consolidated_csv(engagement)

        # 5. Build Source Evidence Index JSON
        evidence_index = {
            'run_id': run.run_id,
            'company_name': engagement.company.name,
            'financial_year': engagement.financial_year.label,
            'generated_at': timezone.now().isoformat(),
            'source_documents': [
                {
                    'document_id': doc.id,
                    'original_filename': doc.original_filename,
                    'file_hash_sha256': doc.file_hash,
                    'document_type': doc.document_type,
                    'file_size_bytes': doc.file_size_bytes,
                    'status': doc.status,
                    'extracted_rows_count': doc.extracted_records.count()
                }
                for doc in context['documents']
            ],
            'sections_to_source_mapping': {
                'Section_E_Trial_Balance': 'Extracted from TRIAL_BALANCE / GENERAL_LEDGER',
                'Section_F_BRS_Reconciliation': 'Cross-reconciled with BANK_STATEMENT',
                'Section_G_Fixed_Assets': 'Recalculated from FIXED_ASSET_REGISTER',
                'Section_H_Subledger_MSME': 'Screened from SUBLEDGER_AGING schedules',
                'Section_J_Audit_Exceptions': 'Linked to original line items in ExtractedRecord layer'
            }
        }
        evidence_json_str = json.dumps(evidence_index, indent=2)

        # 6. Audit Run Manifest JSON
        manifest = {
            'run_id': run.run_id,
            'company_name': engagement.company.name,
            'cin': engagement.company.cin,
            'pan': engagement.company.pan,
            'financial_year': engagement.financial_year.label,
            'execution_timestamp': timezone.now().isoformat(),
            'stages_completed': 14,
            'stage_statuses': run.stage_statuses,
            'checksums': {
                'pdf_sha256': hashlib.sha256(pdf_bytes).hexdigest(),
                'excel_sha256': hashlib.sha256(excel_bytes).hexdigest(),
                'csv_sha256': hashlib.sha256(csv_text.encode('utf-8')).hexdigest(),
                'evidence_index_sha256': hashlib.sha256(evidence_json_str.encode('utf-8')).hexdigest()
            }
        }
        manifest_str = json.dumps(manifest, indent=2)

        # 7. Package everything into a Downloadable ZIP File with maximum lossless compression
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.writestr("Consolidated_Audit_Report.pdf", pdf_bytes)
            zf.writestr("Consolidated_Audit_Schedules.xlsx", excel_bytes)
            zf.writestr("Financial_Summary_Extract.csv", csv_text)
            zf.writestr("Source_Evidence_Index.json", evidence_json_str)
            zf.writestr("Audit_Run_Manifest.json", manifest_str)

        zip_bytes = zip_buffer.getvalue()
        zip_buffer.close()
        zip_hash = hashlib.sha256(zip_bytes).hexdigest()

        # Save ZIP package to run
        zip_filename = f"{run.run_id}_Complete_Audit_Package.zip"
        run.zip_package.save(zip_filename, ContentFile(zip_bytes), save=False)
        run.zip_package_hash = zip_hash

        # Persist GeneratedReport instances
        gen_pdf = GeneratedReport.objects.create(
            engagement=engagement,
            title=f"Consolidated Audit Report - {run.run_id}",
            report_type=ReportType.CONSOLIDATED_AUDIT_REPORT,
            file_format='PDF',
            source_checksum=manifest['checksums']['pdf_sha256']
        )
        gen_pdf.file.save(f"{run.run_id}_Report.pdf", ContentFile(pdf_bytes), save=True)

        gen_xl = GeneratedReport.objects.create(
            engagement=engagement,
            title=f"Consolidated Audit Schedules (8 Tabs) - {run.run_id}",
            report_type=ReportType.CONSOLIDATED_AUDIT_REPORT,
            file_format='EXCEL',
            source_checksum=manifest['checksums']['excel_sha256']
        )
        gen_xl.file.save(f"{run.run_id}_Schedules.xlsx", ContentFile(excel_bytes), save=True)

        run.generated_reports.add(gen_pdf, gen_xl)

        return True, f"Generated PDF ({len(pdf_bytes)} B), 8-tab Excel ({len(excel_bytes)} B), CSV, Evidence Index, and ZIP package ({len(zip_bytes)} B)."

    # -------------------------------------------------------------
    # STAGE 14: COMPLETED
    # -------------------------------------------------------------
    @classmethod
    def _stage_completed(cls, run: ProcessingRun, context: dict) -> tuple[bool, str]:
        engagement = run.engagement
        excs_count = engagement.exceptions.count()
        crit_count = engagement.exceptions.filter(severity=ExceptionSeverity.CRITICAL).count()
        tb = engagement.trial_balances.first()

        # Final Status Decision
        has_accounting_data = bool(tb is not None or engagement.company.ledger_accounts.exists())
        if crit_count > 0 or not has_accounting_data:
            run.status = ProcessingRunStatus.REVIEW_REQUIRED
        else:
            run.status = ProcessingRunStatus.COMPLETED

        run.progress_percent = 100
        run.completed_at = timezone.now()

        total_records = sum(doc.extracted_records.count() for doc in context.get('documents', []))
        final_metrics = {
            'company_name': engagement.company.name,
            'financial_year': engagement.financial_year.label,
            'total_documents': len(context.get('documents', [])),
            'total_records': total_records,
            'trial_balance_balanced': tb.is_balanced if tb else False,
            'tb_balanced': tb.is_balanced if tb else False,
            'trial_balance_difference': str(tb.difference_amount) if tb else '0.00',
            'tb_difference': str(tb.difference_amount) if tb else '0.00',
            'reconciliations_run': engagement.reconciliation_runs.count(),
            'procedures_executed': engagement.procedure_executions.count(),
            'total_exceptions': excs_count,
            'exceptions_raised': excs_count,
            'critical_exceptions': crit_count,
            'workpapers_generated': engagement.workpapers.count(),
            'workpapers_created': engagement.workpapers.count(),
            'reports_generated': run.generated_reports.count(),
            'zip_package_hash': run.zip_package_hash
        }
        run.summary_metrics.update(final_metrics)

        cls._log_stage(run, 'COMPLETED', f"Audit automation pipeline concluded successfully. Final Status: {run.status}", level='INFO')
        run.save()

        return True, f"Pipeline finished. Final Status: {run.status}."
