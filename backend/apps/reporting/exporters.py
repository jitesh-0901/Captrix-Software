import os
import io
import csv
import re
from decimal import Decimal
from datetime import datetime
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, PageBreak, KeepTogether, Image
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.pdfgen import canvas
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from apps.companies.models import Engagement
from apps.ingestion.parsers import parse_indian_amount
from .report_builder import ConsolidatedAuditReportBuilder, DocumentUploadReportBuilder

_FONTS_REGISTERED = False

def ensure_unicode_fonts_registered() -> str:
    """
    Registers DejaVuSans Unicode TrueType fonts supporting the Indian Rupee symbol (₹ / U+20B9)
    and global currency signs across Linux, Windows, and containerized deployments.
    """
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return 'DejaVuSans'

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfbase.pdfmetrics import registerFontFamily

    font_dir = os.path.join(os.path.dirname(__file__), 'assets', 'fonts')
    reg = os.path.join(font_dir, 'DejaVuSans.ttf')
    bold = os.path.join(font_dir, 'DejaVuSans-Bold.ttf')
    oblique = os.path.join(font_dir, 'DejaVuSans-Oblique.ttf')
    bold_oblique = os.path.join(font_dir, 'DejaVuSans-BoldOblique.ttf')

    # Fallback to Windows Fonts directory if local assets missing
    if not os.path.exists(reg):
        reg = r'C:\Windows\Fonts\arial.ttf'
        bold = r'C:\Windows\Fonts\arialbd.ttf'
        oblique = r'C:\Windows\Fonts\ariali.ttf'
        bold_oblique = r'C:\Windows\Fonts\arialbi.ttf'

    if os.path.exists(reg) and os.path.exists(bold):
        try:
            pdfmetrics.registerFont(TTFont('DejaVuSans', reg))
            pdfmetrics.registerFont(TTFont('DejaVuSans-Bold', bold))
            pdfmetrics.registerFont(TTFont('DejaVuSans-Oblique', oblique if os.path.exists(oblique) else reg))
            pdfmetrics.registerFont(TTFont('DejaVuSans-BoldOblique', bold_oblique if os.path.exists(bold_oblique) else bold))
            registerFontFamily(
                'DejaVuSans',
                normal='DejaVuSans',
                bold='DejaVuSans-Bold',
                italic='DejaVuSans-Oblique',
                boldItalic='DejaVuSans-BoldOblique'
            )
            _FONTS_REGISTERED = True
            return 'DejaVuSans'
        except Exception:
            pass

    return 'Helvetica'


class NumberedCanvas(canvas.Canvas):
    """Adds running headers and 'Page X of Y' footers to ReportLab PDFs with stream compression"""
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('pageCompression', 1)
        super().__init__(*args, **kwargs)
        self._pageCompression = 1
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, page_count):
        self.saveState()
        font_name = ensure_unicode_fonts_registered()
        self.setFont(font_name, 8)
        self.setFillColor(colors.HexColor('#64748b'))
        
        # Header (pages > 1)
        if self._pageNumber > 1:
            self.drawString(36, 756, "CAPTRIX — INDEPENDENT FINANCIAL AUDIT & STATUTORY ASSURANCE")
            self.setStrokeColor(colors.HexColor('#cbd5e1'))
            self.setLineWidth(0.5)
            self.line(36, 750, 576, 750)

        # Footer (all pages)
        self.setStrokeColor(colors.HexColor('#cbd5e1'))
        self.setLineWidth(0.5)
        self.line(36, 42, 576, 42)
        page_str = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(576, 30, page_str)
        self.drawString(36, 30, "CONFIDENTIAL — STRICTLY FOR AUDIT COMMITTEE & QUALIFIED CA REVIEW")
        self.restoreState()


class ReportExporterService:
    """
    Exports full consolidated audit reports and document processing reports
    to PDF, Excel (multi-tab XLSX), and CSV.
    """

    @classmethod
    def export_consolidated_pdf(cls, engagement) -> bytes:
        if not isinstance(engagement, Engagement):
            engagement = Engagement.objects.get(id=engagement)
        rep_data = ConsolidatedAuditReportBuilder.build_report(engagement)
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=36,
            leftMargin=36,
            topMargin=46,
            bottomMargin=48,
            pageCompression=1
        )
        styles = getSampleStyleSheet()
        font_family = ensure_unicode_fonts_registered()
        bold_font = 'DejaVuSans-Bold' if font_family == 'DejaVuSans' else 'Helvetica-Bold'
        reg_font = 'DejaVuSans' if font_family == 'DejaVuSans' else 'Helvetica'
        italic_font = 'DejaVuSans-Oblique' if font_family == 'DejaVuSans' else 'Helvetica-Oblique'

        # Typography Styles
        title_style = ParagraphStyle(
            'RepTitle', parent=styles['Heading1'], fontSize=13, leading=16,
            textColor=colors.HexColor('#0b132b'), fontName=bold_font, spaceAfter=2
        )
        subtitle_style = ParagraphStyle(
            'RepSubtitle', parent=styles['Normal'], fontSize=7.5, leading=10,
            textColor=colors.HexColor('#64748b'), fontName=italic_font, spaceAfter=3
        )
        h2_style = ParagraphStyle(
            'RepH2', parent=styles['Heading2'], fontSize=9.5, leading=12,
            textColor=colors.HexColor('#1d63ed'), fontName=bold_font, spaceBefore=4, spaceAfter=2
        )
        h3_style = ParagraphStyle(
            'RepH3', parent=styles['Heading3'], fontSize=8, leading=10.5,
            textColor=colors.HexColor('#0f172a'), fontName=bold_font, spaceBefore=3, spaceAfter=1.5
        )
        body_style = ParagraphStyle(
            'RepBody', parent=styles['Normal'], fontSize=7.2, leading=9.2,
            textColor=colors.HexColor('#1e293b'), fontName=reg_font
        )
        body_bold_style = ParagraphStyle(
            'RepBodyBold', parent=styles['Normal'], fontSize=7.2, leading=9.2,
            textColor=colors.HexColor('#0f172a'), fontName=bold_font
        )
        draft_banner_style = ParagraphStyle(
            'DraftBanner', parent=styles['Normal'], fontSize=7.5, leading=9.5,
            textColor=colors.HexColor('#b91c1c'), fontName=bold_font,
            alignment=1, spaceAfter=4
        )
        disclaimer_style = ParagraphStyle(
            'RepDisclaimer', parent=styles['Normal'], fontSize=6.5, leading=8.5,
            textColor=colors.HexColor('#64748b'), fontName=reg_font
        )
        th_style = ParagraphStyle(
            'TableHead', parent=styles['Normal'], fontSize=7.2, leading=9.0,
            fontName=bold_font, textColor=colors.whitesmoke
        )
        th_right_style = ParagraphStyle(
            'TableHeadRight', parent=styles['Normal'], fontSize=7.2, leading=9.0,
            fontName=bold_font, textColor=colors.whitesmoke, alignment=2
        )
        th_center_style = ParagraphStyle(
            'TableHeadCenter', parent=styles['Normal'], fontSize=7.2, leading=9.0,
            fontName=bold_font, textColor=colors.whitesmoke, alignment=1
        )
        td_style = ParagraphStyle(
            'TableCell', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=reg_font, textColor=colors.HexColor('#1e293b')
        )
        td_indent_style = ParagraphStyle(
            'TableCellIndent', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=reg_font, textColor=colors.HexColor('#334155'), leftIndent=12
        )
        td_indent2_style = ParagraphStyle(
            'TableCellIndent2', parent=styles['Normal'], fontSize=6.8, leading=8.5,
            fontName=reg_font, textColor=colors.HexColor('#475569'), leftIndent=22
        )
        td_bold_style = ParagraphStyle(
            'TableCellBold', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=bold_font, textColor=colors.HexColor('#0f172a')
        )
        td_bold_indent_style = ParagraphStyle(
            'TableCellBoldIndent', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=bold_font, textColor=colors.HexColor('#0f172a'), leftIndent=12
        )
        td_right_style = ParagraphStyle(
            'TableCellRight', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=reg_font, textColor=colors.HexColor('#1e293b'), alignment=2
        )
        td_right_bold_style = ParagraphStyle(
            'TableCellRightBold', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=bold_font, textColor=colors.HexColor('#0f172a'), alignment=2
        )
        td_center_style = ParagraphStyle(
            'TableCellCenter', parent=styles['Normal'], fontSize=7.0, leading=8.8,
            fontName=reg_font, textColor=colors.HexColor('#1e293b'), alignment=1
        )
        td_stat_style = ParagraphStyle(
            'TableStat', parent=styles['Normal'], fontSize=6.8, leading=8.4,
            fontName=reg_font, textColor=colors.HexColor('#1e293b')
        )
        td_stat_center = ParagraphStyle(
            'TableStatCenter', parent=styles['Normal'], fontSize=6.5, leading=8.0,
            fontName=reg_font, textColor=colors.HexColor('#1e293b'), alignment=1
        )

        def p_cell(val, style=td_style):
            if isinstance(val, (Paragraph, Table, Image)):
                return val
            text = str(val if val is not None else '').replace('\n', '<br/>')
            return Paragraph(text, style)

        def p_head(val, style=th_style):
            text = f"<b>{str(val if val is not None else '')}</b>"
            return Paragraph(text, style)

        elements = []

        # DRAFT NOTICE BANNER & INTEGRITY GATE EVALUATION
        from .integrity_gate import ReportIntegrityGateService
        creds = {}
        # Metadata and a formatted UDIN are not trusted external verification.
        gate_result = ReportIntegrityGateService.evaluate_integrity(engagement, ca_credentials=creds)
        can_sign = gate_result.get('is_ready_for_final_issue', False)
        is_final = engagement.is_finalized and can_sign
        sec_b = rep_data['section_b']
        sec_c = rep_data['section_c']
        sec_f = rep_data.get('section_f') or {}
        sec_g = rep_data['section_g']
        sec_h = rep_data['section_h']
        sec_j = rep_data['section_j']
        unreviewed_wps = sec_b.get('unreviewed_workpapers_count', 0)
        total_wps = sec_b.get('total_workpapers', 6)
        has_fin_data = sec_b.get('financial_data_available', False)

        def fmt_curr(val, force_zero=False):
            if val is None or str(val).strip() in ['', 'None']:
                return "Not calculated / Insufficient data" if not has_fin_data else "₹0.00"
            try:
                d = Decimal(str(val))
                if d == Decimal('0.00') and not has_fin_data and not force_zero:
                    return "Not calculated / Insufficient data"
                return f"₹{d:,.2f}"
            except Exception:
                return "Not calculated / Insufficient data" if not has_fin_data else "₹0.00"

        crit_excs = sec_b.get('critical_unresolved_exceptions', 0)
        high_excs = sec_b.get('high_unresolved_exceptions', 0)
        open_high_crit = crit_excs + high_excs
        approved_wps = sec_b.get('approved_workpapers_count', total_wps - unreviewed_wps)
        partner_wps = sec_b.get('partner_authorized_workpapers_count', 0)

        # =========================================================================
        # PAGE 1: AUDIT ENGAGEMENT COVER & EXECUTIVE SUMMARY DASHBOARD
        # =========================================================================
        if not is_final or unreviewed_wps > 0 or open_high_crit > 0:
            blocker_text = ""
            if gate_result.get('blockers'):
                blocker_text = f" &bull; INTEGRITY GATE BLOCKERS: {'; '.join(gate_result['blockers'][:2])}"
            elements.append(Paragraph(
                f"<b>[DRAFT AUDIT FILE — {approved_wps} OF {total_wps} WORKPAPERS APPROVED &bull; "
                f"PARTNER AUTHORIZATION PENDING &bull; {open_high_crit} HIGH/CRITICAL EXCEPTIONS OPEN{blocker_text}]</b>",
                draft_banner_style
            ))
        else:
            elements.append(Paragraph(
                "<b>[FINAL CERTIFIED STATUTORY AUDIT REPORT &bull; INDEPENDENT CA PARTNER AUTHORIZED &bull; UDIN GENERATED]</b>",
                ParagraphStyle('FinalBanner', parent=draft_banner_style, textColor=colors.HexColor('#166534'))
            ))

        elements.append(Paragraph("<b>CAPTRIX — AUDIT & ASSURANCE PLATFORM</b>", h2_style))
        elements.append(Paragraph("<b>INDEPENDENT STATUTORY AUDIT & FINANCIAL REPORT PACK</b>", title_style))
        elements.append(Paragraph(
            "Pursuant to Section 129, 134, 139, 143 of the Companies Act, 2013 and Standards on Auditing (SAs) issued by ICAI",
            subtitle_style
        ))
        elements.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor('#1d63ed'), spaceAfter=5))

        # Corporate Master Data Card (Width: 540 = [110, 160, 110, 160])
        company_rows = [
            [p_cell("Legal Entity Name:", td_bold_style), p_cell(rep_data['company_name'], td_bold_style),
             p_cell("Entity Structure:", td_bold_style), p_cell(rep_data['section_a']['entity_type'])],
            [p_cell("Corporate ID (CIN):", td_bold_style), p_cell(rep_data['section_a']['cin']),
             p_cell("Permanent A/C (PAN):", td_bold_style), p_cell(rep_data['section_a']['pan'])],
            [p_cell("Financial Year:", td_bold_style), p_cell(rep_data['financial_year'], td_bold_style),
             p_cell("Audit Period:", td_bold_style), p_cell(rep_data['section_a'].get('reporting_period', '01-Apr to 31-Mar'))],
            [p_cell("Engagement Scope:", td_bold_style), p_cell(rep_data['section_a']['engagement_type']),
             p_cell("Report Compiled On:", td_bold_style), p_cell(datetime.now().strftime('%d-%b-%Y %H:%M IST'))]
        ]
        t_corp = Table(company_rows, colWidths=[110, 160, 110, 160])
        t_corp.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fafc')),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 2.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(t_corp)
        elements.append(Spacer(1, 4))

        # 1. Executive Summary & Financial Highlights
        elements.append(Paragraph("<b>1. Executive Summary & Financial Highlights</b>", h2_style))

        # BRS status text
        brs_raw = sec_b.get('reconciliation_status', 'NOT_PERFORMED')
        brs_summary = sec_f.get('bank_reconciliation_summary') or {}
        stale_cnt = brs_summary.get('stale_cheques_count', 0)
        unm_cnt = sec_f.get('bank_recon_details', {}).get('unmatched_count', 0)
        unrec_diff = Decimal(str(sec_f.get('bank_recon_details', {}).get('unreconciled_difference', '0.00')))
        if brs_raw == 'BALANCED' and stale_cnt == 0 and unm_cnt == 0 and unrec_diff == Decimal('0.00'):
            brs_text = "RECONCILED (General Ledger matches Bank Statement with ₹0.00 variance and 0 stale cheques)"
        elif unrec_diff > Decimal('0.00'):
            extra_notes = []
            if stale_cnt > 0:
                extra_notes.append(f"{stale_cnt} stale cheques >90 days")
            if unm_cnt > 0:
                extra_notes.append(f"{unm_cnt} timing/unmatched items")
            notes_str = f" ({'; '.join(extra_notes)})" if extra_notes else ""
            brs_text = f"REVIEW_REQUIRED (GL does not match bank passbook / statement — unreconciled variance of {fmt_curr(unrec_diff)}{notes_str})"
        elif brs_raw in ['REVIEW_REQUIRED', 'IN_PROGRESS'] or stale_cnt > 0 or unm_cnt > 0:
            extra_notes = []
            if stale_cnt > 0:
                extra_notes.append(f"{stale_cnt} stale cheques >90 days")
            if unm_cnt > 0:
                extra_notes.append(f"{unm_cnt} timing/unmatched items")
            notes_str = f" ({'; '.join(extra_notes)})" if extra_notes else ""
            brs_text = f"REVIEW_REQUIRED (Arithmetic balance verified, but timing differences & unmatched items require review{notes_str})"
        elif brs_raw == 'NOT_PERFORMED':
            brs_text = "NOT RECONCILED / INSUFFICIENT DATA (Bank Statement not uploaded)"
        else:
            brs_text = f"{brs_raw} (Audit review required)"

        # Materiality benchmark
        pbt_val = Decimal(str(sec_c.get('net_profit_loss', 0)))
        mat_val = Decimal(str(sec_b.get('overall_materiality', '500000.00')))
        rev_val = Decimal(str(sec_c.get('revenue_from_operations', 0)))
        tot_ast_val = Decimal(str(sec_c.get('total_assets', 0)))
        if pbt_val > Decimal('0.00'):
            mat_text = f"₹{mat_val:,.2f} (Benchmark: 5% of Profit Before Tax)"
        elif rev_val > Decimal('0.00') or tot_ast_val > Decimal('0.00'):
            mat_text = f"₹{mat_val:,.2f} (Benchmark: 0.5% of Turnover / Total Assets — PBT is loss/nil)"
        else:
            mat_text = f"₹{mat_val:,.2f} (Statutory benchmark: Capital / Asset base)"

        # Working papers text (SA 230 Preparation & Review vs Partner Authorization)
        if open_high_crit > 0:
            wp_text = f"{approved_wps} of {total_wps} Reviewed (SA 230 File Documented &bull; {open_high_crit} High/Critical Exceptions Open &bull; Partner Authorization Pending)"
        elif unreviewed_wps > 0 or total_wps == 0:
            wp_text = f"{approved_wps} of {total_wps} Reviewed (DRAFT — Final conclusion pending partner authorization)"
        elif not is_final:
            wp_text = f"{total_wps} of {total_wps} Reviewed (SA 230 File Documented &bull; Partner Authorization Pending)"
        else:
            wp_text = f"{total_wps} of {total_wps} Signed Off & Partner Authorized"

        procs_exec = sec_b.get('audit_procedures_executed', 0)
        procs_pass = sec_b.get('procedures_passed', 0)
        open_excs = sec_b.get('open_exceptions_count', 0)
        procs_excs = sec_b.get('procedures_with_exceptions', 0)
        if open_excs > 0 or procs_excs > 0:
            exc_display_count = max(open_excs, procs_excs)
            proc_text = f"{procs_exec} Executed ({exc_display_count} Exceptions Noted — Review Required)"
        else:
            proc_text = f"{procs_exec} Executed ({procs_pass} Clean, 0 Exceptions Noted)"

        bs_is_bal = sec_c.get('balance_sheet_balanced', False)
        bs_var = parse_indian_amount(sec_c.get('balance_sheet_difference', '0.00')) or Decimal('0.00')
        tot_ast_val = parse_indian_amount(sec_c.get('total_assets', '0.00')) or Decimal('0.00')
        tot_eq_liab_val = parse_indian_amount(sec_c.get('total_equity_and_liabilities', '0.00')) or Decimal('0.00')

        if not has_fin_data:
            bs_eq_desc = "NOT_COMPUTED (Awaiting financial statements upload)"
        elif bs_is_bal and bs_var < Decimal('0.01'):
            bs_eq_desc = f"BALANCED (Total Assets: ₹{tot_ast_val:,.2f} = Total Equity & Liab: ₹{tot_eq_liab_val:,.2f})"
        else:
            bs_eq_desc = f"UNBALANCED (Total Assets: ₹{tot_ast_val:,.2f}, Total Equity & Liab: ₹{tot_eq_liab_val:,.2f}, Variance: ₹{bs_var:,.2f})"

        tb_status_raw = sec_b.get('trial_balance_status', 'NOT_COMPUTED')
        tb_diff_val = parse_indian_amount(sec_b.get('trial_balance_difference', '0.00')) or Decimal('0.00')
        if tb_status_raw.startswith('BALANCED'):
            tb_desc = "BALANCED (Debits equal Credits mathematically with ₹0.00 variance)"
        elif 'UNBALANCED' in tb_status_raw:
            tb_desc = f"UNBALANCED (Variance of ₹{tb_diff_val:,.2f})"
        else:
            tb_desc = f"{tb_status_raw} (Awaiting trial balance upload)"

        # Revenue evidence verification status
        rev_ev = gate_result.get('gate_statuses', {}).get('procedure_evidence_gate', {}).get('revenue_cutoff_gstr1_eway', {})
        has_rev_ev = rev_ev.get('has_evidence', False)
        rev_amt_val = Decimal(str(sec_c.get('revenue_from_operations', 0) or 0))
        rev_amt_str = fmt_curr(sec_c.get('revenue_from_operations'))
        rev_display = (
            f"{rev_amt_str} (GSTR-1 / Sales Register & E-Way Bill verified)"
            if has_rev_ev
            else f"{rev_amt_str} (Revenue evidence not independently verified)"
        )

        # Readiness status
        blocker_count = len(gate_result.get('blockers', []))
        if is_final:
            readiness_text = "READY FOR STATUTORY SIGN-OFF (All working papers approved, reconciliations balanced & AJEs posted)"
        else:
            readiness_text = f"IN PROGRESS (Draft workpaper only — {blocker_count} statutory integrity blockers pending partner review)"

        summary_rows = [
            [p_head("Reported Audit Parameter / Focus Area"), p_head("Financial Figure & Statutory Verification Status")],
            [p_cell("Trial Balance Equilibrium (SA 500)", td_bold_style), p_cell(tb_desc)],
            [p_cell("Balance Sheet Equilibrium (Schedule III)", td_bold_style), p_cell(bs_eq_desc)],
            [p_cell("Bank Reconciliation (BRS / Passbook)", td_bold_style), p_cell(brs_text)],
            [p_cell("Revenue from Operations (Turnover)", td_bold_style), p_cell(rev_display)],
            [p_cell("Total Operating & Administrative Expenses", td_bold_style), p_cell(fmt_curr(sec_c.get('total_expenses')))],
            [p_cell("Net Profit / (Loss) for the Financial Year", td_bold_style), p_cell(fmt_curr(sec_c.get('net_profit_loss')))],
            [p_cell("Total Balance Sheet Assets (Gross Value)", td_bold_style), p_cell(fmt_curr(sec_c.get('total_assets')))],
            [p_cell("Planning Materiality Threshold (SA 320)", td_bold_style), p_cell(mat_text)],
            [p_cell("Statutory Audit Procedures Executed", td_bold_style), p_cell(proc_text)],
            [p_cell("Audit Working Papers (SA 230 Quality File)", td_bold_style), p_cell(wp_text)],
            [p_cell("Auditor Opinion Readiness Status", td_bold_style), p_cell(readiness_text)]
        ]
        t_summary = Table(summary_rows, colWidths=[180, 360])
        t_summary.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b132b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 2.0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2.0),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(t_summary)
        elements.append(Spacer(1, 4))

        # Scope and Methodology Note
        elements.append(Paragraph(
            "<b>Automated processing scope & document lineage:</b> Captrix processed the uploaded records and ran configured "
            "mathematical checks where supported. Extraction and arithmetic checks do not constitute independent audit verification "
            "or establish statutory compliance. Missing source records, unresolved reconciliations, exceptions, and reviewer decisions "
            "are listed in the relevant schedules; conclusions remain subject to qualified auditor review.",
            disclaimer_style
        ))

        # Extract full ending calendar year for statutory titles (e.g. 'FY 2025-26' -> '2026')
        fy_raw = str(rep_data.get('financial_year', 'FY 2024-25'))
        if '-' in fy_raw:
            end_yr_part = fy_raw.split('-')[-1].strip()
            end_cal_year = f"20{end_yr_part}" if len(end_yr_part) == 2 else end_yr_part
        else:
            end_cal_year = fy_raw.replace('FY', '').strip()
        prev_cal_year = str(int(end_cal_year) - 1) if end_cal_year.isdigit() else "Previous Year"

        # =========================================================================
        # PAGE 2: SCHEDULE III (DIVISION I) — FORMAL BALANCE SHEET
        # =========================================================================
        elements.append(PageBreak())

        fs = sec_c.get('financial_statements') or {}
        bs_data = fs.get('balance_sheet') or {}
        eq_liab = bs_data.get('equity_and_liabilities') or {}
        bs_assets = bs_data.get('assets') or {}
        sf = eq_liab.get('shareholders_funds') or {}
        ncl = eq_liab.get('non_current_liabilities') or {}
        cl = eq_liab.get('current_liabilities') or {}
        nca = bs_assets.get('non_current_assets') or {}
        ca = bs_assets.get('current_assets') or {}

        # Exact arithmetic computation for Current Liabilities components and subtotal
        msme_val = parse_indian_amount(sec_g.get('tb_msme_trade_payables', sec_g.get('msme_total_outstanding', '0.00'))) or Decimal('0.00')
        tot_tp_cl = parse_indian_amount(cl.get('trade_payables', sec_c.get('trade_payables', '0.00'))) or Decimal('0.00')
        if tot_tp_cl > Decimal('0.00') and msme_val <= tot_tp_cl:
            other_tp_val = tot_tp_cl - msme_val
        else:
            other_tp_val = parse_indian_amount(sec_g.get('tb_other_trade_payables', cl.get('trade_payables', '0.00'))) or Decimal('0.00')
            if tot_tp_cl == Decimal('0.00'):
                tot_tp_cl = msme_val + other_tp_val

        st_borrow_val = parse_indian_amount(cl.get('short_term_borrowings', '0.00')) or Decimal('0.00')
        oth_cur_val = parse_indian_amount(cl.get('other_current_liabilities', '0.00')) or Decimal('0.00')
        st_prov_val = parse_indian_amount(cl.get('short_term_provisions', '0.00')) or Decimal('0.00')
        cl_computed_total = st_borrow_val + tot_tp_cl + oth_cur_val + st_prov_val

        sf_total = parse_indian_amount(sf.get('total', sec_c.get('total_equity'))) or Decimal('0.00')
        ncl_total = parse_indian_amount(ncl.get('total', '0.00')) or Decimal('0.00')
        tot_eq_liab_computed = sf_total + ncl_total + cl_computed_total

        elements.append(Paragraph(f"<b>2. Balance Sheet as at 31st March {end_cal_year}</b>", h2_style))
        elements.append(Paragraph(
            f"<b>{rep_data['company_name']}</b> &bull; CIN: {rep_data['section_a']['cin']}<br/>"
            "<b>SCHEDULE III (DIVISION I) — FORMAT OF BALANCE SHEET PURSUANT TO SECTION 129 OF THE COMPANIES ACT, 2013</b><br/>"
            "<i>(All amounts in Indian Rupees ₹, rounded to two decimal places)</i>",
            subtitle_style
        ))

        # Balance Sheet Table (Width: 540 = [270, 45, 115, 110])
        bs_table_data = [
            [p_head("Particulars", th_style), p_head("Note", th_center_style),
             p_head(f"As at 31-Mar-{end_cal_year} (₹)", th_right_style), p_head(f"As at 31-Mar-{prev_cal_year} (₹)", th_right_style)],

            # I. EQUITY AND LIABILITIES
            [p_cell("I. EQUITY AND LIABILITIES", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(1) Shareholders' Funds", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Share Capital", td_indent_style), p_cell("1", td_center_style), p_cell(fmt_curr(sf.get('share_capital', sec_c.get('total_equity'))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Reserves and Surplus", td_indent_style), p_cell("2", td_center_style), p_cell(fmt_curr(sf.get('reserves_and_surplus', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Money received against share warrants", td_indent_style), p_cell("3", td_center_style), p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("Sub-total: Shareholders' Funds", td_bold_indent_style), p_cell(""), p_cell(fmt_curr(sf_total), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("(2) Share application money pending allotment", td_indent_style), p_cell("4", td_center_style), p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],

            [p_cell("(3) Non-Current Liabilities", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Long-term borrowings", td_indent_style), p_cell("5", td_center_style), p_cell(fmt_curr(ncl.get('long_term_borrowings', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Deferred tax liabilities (Net)", td_indent_style), p_cell("6", td_center_style), p_cell(fmt_curr(ncl.get('deferred_tax_liabilities', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Other long-term liabilities", td_indent_style), p_cell("7", td_center_style), p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(d) Long-term provisions", td_indent_style), p_cell("8", td_center_style), p_cell(fmt_curr(ncl.get('long_term_provisions', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("Sub-total: Non-Current Liabilities", td_bold_indent_style), p_cell(""), p_cell(fmt_curr(ncl_total, force_zero=True), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("(4) Current Liabilities", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Short-term borrowings", td_indent_style), p_cell("9", td_center_style), p_cell(fmt_curr(str(st_borrow_val), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Trade payables:", td_indent_style), p_cell("10", td_center_style), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(A) Total outstanding dues of micro & small enterprises (MSME)", td_indent2_style), p_cell("10A", td_center_style), p_cell(fmt_curr(str(msme_val), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(B) Total outstanding dues of creditors other than micro & small", td_indent2_style), p_cell("10B", td_center_style), p_cell(fmt_curr(str(other_tp_val), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Other current liabilities", td_indent_style), p_cell("11", td_center_style), p_cell(fmt_curr(str(oth_cur_val), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(d) Short-term provisions", td_indent_style), p_cell("12", td_center_style), p_cell(fmt_curr(str(st_prov_val), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("Sub-total: Current Liabilities", td_bold_indent_style), p_cell(""), p_cell(fmt_curr(str(cl_computed_total)), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("<b>TOTAL EQUITY AND LIABILITIES</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(tot_eq_liab_computed), td_right_bold_style),
             p_cell("—", td_right_style)],

            # II. ASSETS
            [p_cell("II. ASSETS", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(1) Non-Current Assets", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Property, Plant and Equipment and Intangible Assets:", td_indent_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(i) Property, Plant and Equipment (PPE)", td_indent2_style), p_cell("13", td_center_style), p_cell(fmt_curr(nca.get('property_plant_equipment', nca.get('property_plant_and_equipment', sec_c.get('property_plant_equipment')))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(ii) Intangible assets", td_indent2_style), p_cell("14", td_center_style), p_cell(fmt_curr(nca.get('intangible_assets', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(iii) Capital work-in-progress (CWIP)", td_indent2_style), p_cell("15", td_center_style), p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Non-current investments", td_indent_style), p_cell("16", td_center_style), p_cell(fmt_curr(nca.get('non_current_investments', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Deferred tax assets (Net)", td_indent_style), p_cell("17", td_center_style), p_cell(fmt_curr(nca.get('deferred_tax_assets', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(d) Long-term loans and advances", td_indent_style), p_cell("18", td_center_style), p_cell(fmt_curr(nca.get('long_term_loans_and_advances', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("Sub-total: Non-Current Assets", td_bold_indent_style), p_cell(""), p_cell(fmt_curr(nca.get('total', sec_c.get('property_plant_equipment'))), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("(2) Current Assets", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Current investments", td_indent_style), p_cell("19", td_center_style), p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Inventories", td_indent_style), p_cell("20", td_center_style), p_cell(fmt_curr(ca.get('inventories', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Trade receivables", td_indent_style), p_cell("21", td_center_style), p_cell(fmt_curr(ca.get('trade_receivables', sec_c.get('trade_receivables'))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(d) Cash and cash equivalents (Bank & Cash)", td_indent_style), p_cell("22", td_center_style), p_cell(fmt_curr(ca.get('cash_and_cash_equivalents', sec_c.get('cash_and_bank_balances'))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(e) Short-term loans and advances", td_indent_style), p_cell("23", td_center_style), p_cell(fmt_curr(ca.get('short_term_loans_and_advances', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(f) Other current assets", td_indent_style), p_cell("24", td_center_style), p_cell(fmt_curr(ca.get('other_current_assets', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("Sub-total: Current Assets", td_bold_indent_style), p_cell(""), p_cell(fmt_curr(ca.get('total', '0.00'), force_zero=True), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("<b>TOTAL ASSETS</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(bs_data.get('total_assets', sec_c.get('total_assets'))), td_right_bold_style),
             p_cell("—", td_right_style)]
        ]

        t_bs = Table(bs_table_data, colWidths=[270, 45, 115, 110])
        t_bs.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b132b')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e2e8f0')),
            ('BACKGROUND', (0, 1), (-1, 1), colors.HexColor('#f1f5f9')),  # Equity & Liab header
            ('BACKGROUND', (0, 6), (-1, 6), colors.HexColor('#f8fafc')),  # Subtotal SF
            ('BACKGROUND', (0, 13), (-1, 13), colors.HexColor('#f8fafc')), # Subtotal NCL
            ('BACKGROUND', (0, 21), (-1, 21), colors.HexColor('#f8fafc')), # Subtotal CL
            ('BACKGROUND', (0, 22), (-1, 22), colors.HexColor('#e2e8f0')), # Total Eq & Liab
            ('BACKGROUND', (0, 23), (-1, 23), colors.HexColor('#f1f5f9')), # Assets header
            ('BACKGROUND', (0, 31), (-1, 31), colors.HexColor('#f8fafc')), # Subtotal NCA
            ('BACKGROUND', (0, 38), (-1, 38), colors.HexColor('#f8fafc')), # Subtotal CA
            ('BACKGROUND', (0, 39), (-1, 39), colors.HexColor('#e2e8f0')), # Total Assets
            ('TOPPADDING', (0, 0), (-1, -1), 1.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('LINEBELOW', (0, 22), (-1, 22), 1.2, colors.HexColor('#0b132b')),
            ('LINEBELOW', (0, 39), (-1, 39), 1.2, colors.HexColor('#0b132b')),
        ]))
        elements.append(t_bs)
        elements.append(Spacer(1, 3))

        # Balance Sheet Footing & Verification Callout Box (Deterministic Variance Calculation)
        tot_ast_dec = Decimal(str(bs_data.get('total_assets', sec_c.get('total_assets') or 0)))
        tot_eq_dec = tot_eq_liab_computed
        bs_diff = abs(tot_ast_dec - tot_eq_dec)
        is_bs_eq = (bs_diff < Decimal('1.00'))

        if is_bs_eq:
            bs_callout_text = (
                f"<b>✓ Balance Sheet Equilibrium Verified:</b> Total Assets ({fmt_curr(tot_ast_dec)}) = "
                f"Total Equity & Liabilities ({fmt_curr(tot_eq_dec)}) &bull; Net Difference: ₹0.00 (Balanced)<br/>"
                "<font size=6 color='#64748b'><i>The accompanying notes 1 to 24 form an integral part of these financial statements. "
                "Mathematical footing check only; this does not establish statutory compliance or audit evidence.</i></font>"
            )
            callout_bg = colors.HexColor('#f0fdf4')
            callout_border = colors.HexColor('#16a34a')
        else:
            bs_callout_text = (
                f"<b>⚠ Balance Sheet Footing Disequilibrium Detected:</b> Total Assets ({fmt_curr(tot_ast_dec)}) ≠ "
                f"Total Equity & Liabilities ({fmt_curr(tot_eq_dec)}) &bull; Unreconciled Variance: {fmt_curr(bs_diff)}<br/>"
                "<font size=6 color='#dc2626'><i><b>REVIEW REQUIRED:</b> Schedule III Balance Sheet does not balance. "
                "Statutory sign-off is blocked until the underlying ledger mappings or missing balances are reconciled.</i></font>"
            )
            callout_bg = colors.HexColor('#fef2f2')
            callout_border = colors.HexColor('#dc2626')

        bs_callout = [[p_cell(bs_callout_text, td_style)]]
        t_bs_callout = Table(bs_callout, colWidths=[540])
        t_bs_callout.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), callout_bg),
            ('BOX', (0, 0), (-1, -1), 0.75, callout_border),
            ('TOPPADDING', (0, 0), (-1, -1), 2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(t_bs_callout)

        # =========================================================================
        # PAGE 3: SCHEDULE III — STATEMENT OF PROFIT AND LOSS & KEY RATIOS
        # =========================================================================
        elements.append(PageBreak())

        pl_data = fs.get('profit_and_loss') or {}
        pl_rev = pl_data.get('revenue') or {}
        pl_exp = pl_data.get('expenses') or {}

        elements.append(Paragraph(f"<b>3. Statement of Profit and Loss for the year ended 31st March {end_cal_year}</b>", h2_style))
        elements.append(Paragraph(
            f"<b>{rep_data['company_name']}</b> &bull; CIN: {rep_data['section_a']['cin']}<br/>"
            "<b>SCHEDULE III (DIVISION I) — FORMAT OF STATEMENT OF PROFIT AND LOSS PURSUANT TO SECTION 129</b><br/>"
            "<i>(All amounts in Indian Rupees ₹, rounded to two decimal places)</i>",
            subtitle_style
        ))

        # Profit & Loss Table (Width: 540 = [270, 45, 115, 110])
        pbt_val_calc = pl_data.get('profit_before_tax', pl_data.get('pbt', sec_c.get('net_profit_loss')))
        pat_val_calc = pl_data.get('profit_after_tax', pl_data.get('pat', sec_c.get('net_profit_loss')))
        tax_val_calc = pl_data.get('tax_expense', pl_data.get('tax_provision', '0.00'))

        pl_table_data = [
            [p_head("Particulars", th_style), p_head("Note", th_center_style),
             p_head(f"Year ended 31-Mar-{end_cal_year} (₹)", th_right_style), p_head(f"Year ended 31-Mar-{prev_cal_year} (₹)", th_right_style)],

            [p_cell("I. Revenue from Operations", td_bold_style), p_cell("25", td_center_style),
             p_cell(fmt_curr(pl_rev.get('revenue_from_operations', pl_data.get('revenue_from_operations', sec_c.get('revenue_from_operations')))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("II. Other Income", td_bold_style), p_cell("26", td_center_style),
             p_cell(fmt_curr(pl_rev.get('other_income', pl_data.get('other_income', '0.00')), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("<b>III. Total Revenue (I + II)</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(pl_data.get('total_revenue', sec_c.get('revenue_from_operations'))), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("IV. Expenses:", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(a) Cost of materials consumed / Purchases", td_indent_style), p_cell("27", td_center_style),
             p_cell(fmt_curr(pl_exp.get('cost_of_materials_consumed', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(b) Changes in inventories of finished goods and WIP", td_indent_style), p_cell("28", td_center_style),
             p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(c) Employee benefits expense", td_indent_style), p_cell("29", td_center_style),
             p_cell(fmt_curr(pl_exp.get('employee_benefits_expense', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(d) Finance costs", td_indent_style), p_cell("30", td_center_style),
             p_cell(fmt_curr(pl_exp.get('finance_costs', '0.00'), force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(e) Depreciation and amortization expense", td_indent_style), p_cell("31", td_center_style),
             p_cell(
                 f"₹0.00* (Adj: ₹{Decimal(str(sec_g.get('schedule_ii_book_depreciation', '0.00'))):,.2f})"
                 if (Decimal(str(pl_exp.get('depreciation_and_amortization', pl_exp.get('depreciation_amortization', '0.00')))) == Decimal('0.00')
                     and Decimal(str(sec_g.get('schedule_ii_book_depreciation', '0.00'))) > Decimal('0.00'))
                 else fmt_curr(pl_exp.get('depreciation_and_amortization', pl_exp.get('depreciation_amortization', sec_g.get('schedule_ii_book_depreciation', '0.00'))), force_zero=True),
                 td_right_style
             ), p_cell("—", td_right_style)],
            [p_cell("(f) Other expenses (Administrative & Factory)", td_indent_style), p_cell("32", td_center_style),
             p_cell(fmt_curr(pl_exp.get('other_expenses', sec_c.get('total_expenses'))), td_right_style), p_cell("—", td_right_style)],
            [p_cell("<b>Total Expenses (IV)</b>", td_bold_indent_style), p_cell(""),
             p_cell(fmt_curr(pl_exp.get('total_expenses', sec_c.get('total_expenses'))), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("<b>V. Profit / (Loss) Before Exceptional Items and Tax (III - IV)</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(pbt_val_calc), td_right_bold_style), p_cell("—", td_right_style)],
            [p_cell("VI. Exceptional Items", td_indent_style), p_cell("33", td_center_style),
             p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("<b>VII. Profit / (Loss) Before Tax (PBT) (V - VI)</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(pbt_val_calc), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("VIII. Tax Expense:", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(1) Current tax expense", td_indent_style), p_cell("34", td_center_style),
             p_cell(fmt_curr(tax_val_calc, force_zero=True), td_right_style), p_cell("—", td_right_style)],
            [p_cell("(2) Deferred tax", td_indent_style), p_cell("35", td_center_style),
             p_cell(fmt_curr('0.00', force_zero=True), td_right_style), p_cell("—", td_right_style)],

            [p_cell("<b>IX. Profit / (Loss) for the Year (PAT) (VII - VIII)</b>", td_bold_style), p_cell(""),
             p_cell(fmt_curr(pat_val_calc), td_right_bold_style), p_cell("—", td_right_style)],

            [p_cell("X. Earnings Per Equity Share (Nominal Value of ₹10/- each):", td_bold_style), p_cell(""), p_cell("", td_right_style), p_cell("", td_right_style)],
            [p_cell("(1) Basic (₹)", td_indent_style), p_cell("36", td_center_style),
             p_cell(
                 f"₹{(Decimal(str(pat_val_calc)) / (Decimal(str(sf.get('share_capital', '0.00') or '0.00')) / Decimal('10.00'))).quantize(Decimal('0.01'))}"
                 if Decimal(str(sf.get('share_capital', '0.00') or '0.00')) > Decimal('0.00') else "N/A (No Share Capital)",
                 td_right_style
             ), p_cell("—", td_right_style)],
            [p_cell("(2) Diluted (₹)", td_indent_style), p_cell("36", td_center_style),
             p_cell(
                 f"₹{(Decimal(str(pat_val_calc)) / (Decimal(str(sf.get('share_capital', '0.00') or '0.00')) / Decimal('10.00'))).quantize(Decimal('0.01'))}"
                 if Decimal(str(sf.get('share_capital', '0.00') or '0.00')) > Decimal('0.00') else "N/A (No Share Capital)",
                 td_right_style
             ), p_cell("—", td_right_style)]
        ]

        t_pl = Table(pl_table_data, colWidths=[270, 45, 115, 110])
        t_pl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b132b')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e2e8f0')),
            ('BACKGROUND', (0, 3), (-1, 3), colors.HexColor('#f8fafc')),  # Total Revenue
            ('BACKGROUND', (0, 10), (-1, 10), colors.HexColor('#f8fafc')), # Total Expenses
            ('BACKGROUND', (0, 11), (-1, 11), colors.HexColor('#f1f5f9')), # PBT before exc
            ('BACKGROUND', (0, 13), (-1, 13), colors.HexColor('#e2e8f0')), # PBT
            ('BACKGROUND', (0, 16), (-1, 16), colors.HexColor('#e2e8f0')), # PAT
            ('TOPPADDING', (0, 0), (-1, -1), 1.3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.3),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('LINEBELOW', (0, 16), (-1, 16), 1.2, colors.HexColor('#0b132b')),
        ]))
        elements.append(t_pl)
        elements.append(Spacer(1, 4))

        dep_recalc_num = Decimal(str(sec_g.get('schedule_ii_book_depreciation', '0.00')))
        dep_booked_num = Decimal(str(pl_exp.get('depreciation_and_amortization', pl_exp.get('depreciation_amortization', '0.00'))))
        if dep_booked_num == Decimal('0.00') and dep_recalc_num > Decimal('0.00'):
            pbt_dec = Decimal(str(pbt_val_calc or '0.00'))
            elements.append(Paragraph(
                f"<b>* Note 31 (Depreciation Recalculation & Audit Adjusting Entry AJE-01):</b> The unadjusted trial balance reflects booked "
                f"depreciation expense of ₹0.00 for the financial year. Statutory audit recalculation under Companies Act 2013 Schedule II SLM "
                f"across fixed assets established required depreciation of <b>₹{dep_recalc_num:,.2f}</b>. Proposed Audit Adjusting Entry <b>AJE-01</b> "
                f"(Dr. Depreciation Expense ₹{dep_recalc_num:,.2f} / Cr. Accumulated Depreciation ₹{dep_recalc_num:,.2f}) has been proposed "
                f"and is pending partner authorization and client posting. Post-adjustment Depreciation is ₹{dep_recalc_num:,.2f} and Adjusted PBT is a Loss of ₹{(abs(pbt_dec) + dep_recalc_num):,.2f}.",
                disclaimer_style
            ))
            elements.append(Spacer(1, 3))

        # Mandatory Key Financial Ratios (Schedule III Amendment 2021)
        elements.append(Paragraph("<b>Mandatory Key Financial Ratios (Companies Act Schedule III 2021 Amendment)</b>", h3_style))
        ratios_dict = fs.get('ratios') or sec_c.get('financial_ratios_summary') or {}

        def get_raw_val(keys):
            for k in keys:
                val = ratios_dict.get(k)
                if val is not None:
                    try:
                        return float(val)
                    except (ValueError, TypeError):
                        pass
            return None

        def fmt_ratio(val, suffix="x"):
            if val is None:
                return "—"
            return f"{val:.2f}{suffix}"

        # 1. Current Ratio
        v_cur = get_raw_val(['current_ratio'])
        t_cur = fmt_ratio(v_cur, "x")
        if v_cur is None:
            comm_cur = "Insufficient balance sheet component data"
        elif v_cur < 1.0:
            comm_cur = "Severe liquidity deficit / current liabilities exceed liquid assets"
        elif v_cur < 1.33:
            comm_cur = "Sub-optimal liquidity buffer (below 1.33x statutory benchmark)"
        else:
            comm_cur = "Adequate short-term liquidity posture"

        # 2. Debt to Equity
        v_debt_eq = get_raw_val(['debt_equity_ratio', 'debt_equity', 'debt_to_equity'])
        t_debt_eq = fmt_ratio(v_debt_eq, "x")
        if v_debt_eq is None:
            comm_debt_eq = "Negative net worth / equity eroded by accumulated losses"
        elif v_debt_eq > 2.0:
            comm_debt_eq = "Elevated solvency risk; high debt-to-equity leverage (>2.0x)"
        else:
            comm_debt_eq = "Within conservative solvency threshold (<=2.0x)"

        # 3. DSCR
        v_dscr = get_raw_val(['debt_service_coverage_ratio', 'dscr'])
        t_dscr = fmt_ratio(v_dscr, "x")
        if v_dscr is None:
            comm_dscr = "Debt service due is nil or operating data unavailable"
        elif v_dscr < 1.0:
            comm_dscr = "Debt servicing deficit (<1.0x); operating cash flow insufficient"
        else:
            comm_dscr = "Debt service obligations adequately covered (>=1.0x)"

        # 4. ROE
        v_roe = get_raw_val(['return_on_equity', 'roe_pct', 'roe'])
        t_roe = fmt_ratio(v_roe, "%")
        if v_roe is None:
            comm_roe = "Not calculable: negative equity or zero capital base"
        elif v_roe < 0:
            comm_roe = "Negative return on equity due to net operating loss"
        else:
            comm_roe = "Positive equity return derived from audited net profit"

        # 5. Inventory Turnover
        v_inv = get_raw_val(['inventory_turnover', 'inventory_turnover_ratio'])
        t_inv = fmt_ratio(v_inv, "x")
        comm_inv = f"Inventory turns {v_inv:.2f}x annually against material cost" if v_inv is not None else "Inventory holding/consumption not calculable from data"

        # 6. Trade Receivables Turnover
        v_rec = get_raw_val(['debtors_turnover', 'trade_receivables_turnover_ratio'])
        t_rec = fmt_ratio(v_rec, "x")
        comm_rec = f"Collection turnover velocity: {v_rec:.2f}x of revenue" if v_rec is not None else "Trade receivables turnover not calculable from data"

        # 7. Trade Payables Turnover
        v_pay = get_raw_val(['creditors_turnover', 'trade_payables_turnover_ratio'])
        t_pay = fmt_ratio(v_pay, "x")
        comm_pay = f"Vendor turnover velocity: {v_pay:.2f}x of procurement" if v_pay is not None else "Trade payables turnover not calculable from data"

        # 8. Net Capital Turnover
        v_wc = get_raw_val(['working_capital_turnover', 'net_capital_turnover_ratio'])
        t_wc = fmt_ratio(v_wc, "x")
        comm_wc = f"Working capital productivity: {v_wc:.2f}x" if v_wc is not None else "Negative working capital; current liabilities exceed current assets"

        # 9. Net Profit Margin
        v_npm = get_raw_val(['net_profit_margin_pct', 'npm', 'net_profit_margin'])
        t_npm = fmt_ratio(v_npm, "%")
        if v_npm is None:
            comm_npm = "Revenue is nil; margin not calculable"
        elif v_npm < 0:
            comm_npm = "Net operating loss position / negative operational return"
        else:
            comm_npm = f"Net profit margin is {v_npm:.2f}% on operating turnover"

        # 10. ROCE
        v_roce = get_raw_val(['roce', 'roce_pct'])
        t_roce = fmt_ratio(v_roce, "%")
        if v_roce is None:
            comm_roce = "Capital employed eroded by losses / not calculable"
        elif v_roce < 0:
            comm_roce = "Negative ROCE due to operating losses exceeding capital base"
        else:
            comm_roce = f"Operating return on capital employed is {v_roce:.2f}%"

        ratios_rows = [
            [p_head("Ratio Description", th_style), p_head("Statutory Formula / Components", th_style),
             p_head(f"{rep_data['financial_year']} Value", th_right_style), p_head("Auditor Assessment", th_style)],
            [p_cell("1. Current Ratio", td_bold_style), p_cell("Current Assets / Current Liabilities"), p_cell(t_cur, td_right_style), p_cell(comm_cur)],
            [p_cell("2. Debt-Equity Ratio", td_bold_style), p_cell("Total Debt / Total Shareholders' Equity"), p_cell(t_debt_eq, td_right_style), p_cell(comm_debt_eq)],
            [p_cell("3. Debt Service Coverage Ratio (DSCR)", td_bold_style), p_cell("(PAT + Depn + Int) / Debt Service Due"), p_cell(t_dscr, td_right_style), p_cell(comm_dscr)],
            [p_cell("4. Return on Equity (ROE)", td_bold_style), p_cell("PAT / Average Shareholders' Equity"), p_cell(t_roe, td_right_style), p_cell(comm_roe)],
            [p_cell("5. Inventory Turnover Ratio", td_bold_style), p_cell("Cost of Materials / Average Inventory"), p_cell(t_inv, td_right_style), p_cell(comm_inv)],
            [p_cell("6. Trade Receivables Turnover", td_bold_style), p_cell("Revenue / Average Trade Receivables"), p_cell(t_rec, td_right_style), p_cell(comm_rec)],
            [p_cell("7. Trade Payables Turnover", td_bold_style), p_cell("Purchases / Average Trade Payables"), p_cell(t_pay, td_right_style), p_cell(comm_pay)],
            [p_cell("8. Net Capital Turnover Ratio", td_bold_style), p_cell("Revenue / Working Capital"), p_cell(t_wc, td_right_style), p_cell(comm_wc)],
            [p_cell("9. Net Profit Margin (%)", td_bold_style), p_cell("PAT / Revenue from Operations"), p_cell(t_npm, td_right_style), p_cell(comm_npm)],
            [p_cell("10. Return on Capital Employed (ROCE)", td_bold_style), p_cell("EBIT / Capital Employed"), p_cell(t_roce, td_right_style), p_cell(comm_roce)]
        ]
        t_ratios = Table(ratios_rows, colWidths=[145, 165, 100, 130])
        t_ratios.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_ratios)

        # =========================================================================
        # PAGE 4: CARO 2020 STATUTORY ASSURANCE MATRIX
        # =========================================================================
        elements.append(PageBreak())

        elements.append(Paragraph("<b>4. Draft CARO 2020 Screening Matrix — Auditor Review Required</b>", h2_style))
        elements.append(Paragraph(
            "<b>AUTOMATED DRAFT SCREENING — NOT AN AUDITOR'S REPORT OR ASSURANCE CONCLUSION</b><br/>"
            "<i>Clause conclusions require evidence inspection and independent auditor approval.</i>",
            subtitle_style
        ))
        elements.append(Paragraph(
            "This draft matrix records evidence gaps and screening observations for professional review. It does not state statutory compliance.",
            body_style
        ))
        elements.append(Spacer(1, 3))

        from apps.audit.models import StatutoryClauseAudit
        from apps.audit.statutory_forms import StatutoryFormMatrixEngine
        StatutoryFormMatrixEngine.initialize_and_audit_clauses(engagement)
        clauses_qs = StatutoryClauseAudit.objects.filter(engagement=engagement)

        caro_db_clauses = {c.clause_number: c for c in clauses_qs.filter(form_type='CARO_2020')}

        caro_clauses_data = [
            ("CARO Clause 3(i)(a)", "Property, Plant & Equipment Records",
             "Fixed asset records, supporting invoices, and auditor inspection require review; upload alone does not establish completeness or accuracy.",
             "REVIEW REQUIRED", "(Evidence Review Pending)"),
            ("CARO Clause 3(i)(b)", "Physical Verification of PPE",
             "Physical verification count sheets and rotational verification reports not uploaded; physical existence and condition unverified from source files.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(i)(c)", "Title Deeds of Immovable Property",
             "Title deeds and property registration certificates not uploaded in engagement documents; title deed custody unverified.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(i)(d)", "Revaluation of PPE / Intangibles",
             "Revaluation status is not established from the evidence available to this system.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(i)(e)", "Benami Property Proceedings",
             "Benami property statutory declarations not uploaded; pending formal management representation letter.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(ii)(a)", "Physical Verification of Inventory",
             "Physical inventory count sheets not provided in engagement files; physical verification unverified.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(ii)(b)", "Working Capital Limits > ₹5 Cr",
             "Quarterly lender hypothecation statements and stock returns not uploaded; agreement with books unverified.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(iii)", "Investments, Guarantees & Loans Granted",
             "Specific supporting loan agreements and board approvals not provided; compliance requires independent verification against statutory registers.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(iv)", "Compliance with Sections 185 and 186",
             "Registers of loans and investments u/s 186 not uploaded; compliance unverified from primary files.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(vii)(a)", "Undisputed Statutory Dues",
             "Statutory payment challans and portal receipts (PF, ESI, GST, TDS, IT) not provided; undisputed statutory arrears status unverified.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(vii)(b)", "Disputed Statutory Dues",
             "Appellate orders and demand notices not uploaded; dispute status requires management representation.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(ix)(a)", "Default in Repayment of Borrowings",
             "Bank loan sanction letters and NOCs missing; loan default status unverified from source files.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(xi)", "Fraud Reporting u/s 143(12) / SA 240",
             "No valid first-digit statistical test or complete fraud risk assessment was performed; a statistical screen cannot establish absence of fraud.",
             "REVIEW REQUIRED", "(SA 240 Scrutiny)"),
            ("CARO Clause 3(xvii)", "Cash Losses Incurred",
             "Cash loss status requires complete financial statements, comparative period data, and auditor review.",
             "REVIEW REQUIRED", "(Evidence Review Pending)"),
            ("CARO Clause 3(xviii)", "Resignation of Statutory Auditors",
             "Auditor resignation status is not established from the records available to this system.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(xix)", "Going Concern & Material Uncertainty",
             "On the basis of financial ratios, aging, and expected dates of realization of assets and payment of liabilities, material uncertainty evaluation requires partner assessment.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("CARO Clause 3(xx)", "Corporate Social Responsibility (CSR)",
             "CSR committee minutes and bank transfer receipts for unspent funds not uploaded; CSR compliance unverified.",
             "REVIEW REQUIRED", "(Evidence Pending)")
        ]

        caro_rows = [
            [p_head("CARO Clause & Ref", th_style), p_head("Statutory Focus", th_style),
             p_head("Specific Audit Procedure & Source Evidence", th_style), p_head("Auditor Conclusion", th_center_style)]
        ]

        has_phys = False
        has_deeds = False
        has_far = engagement.fixed_assets.exists()

        for ref, focus, ev_fallback, badge_main, badge_sub in caro_clauses_data:
            # Overwrite with real DB record if present
            clause_key = ref.replace("CARO ", "").strip()

            if clause_key == "Clause 3(i)(a)":
                zero_cost_count = engagement.fixed_assets.filter(original_cost__lte=Decimal('0.00')).count()
                if has_far and zero_cost_count == 0 and engagement.fixed_assets.exists():
                    badge_main = "REVIEW REQUIRED"
                    badge_sub = "(Evidence Review Pending)"
                    ev_text = "Fixed asset records are available for review; completeness, supporting invoices, physical existence, and title require auditor verification."
                else:
                    badge_main = "REVIEW REQUIRED"
                    badge_sub = "(Evidence Pending)"
                    if zero_cost_count > 0:
                        ev_text = f"Fixed Asset Register contains {zero_cost_count} asset item(s) with zero acquisition cost; cost verification required."
                    else:
                        ev_text = "Fixed Asset Register not provided in engagement files; maintenance of proper records unverified."
            elif clause_key == "Clause 3(i)(b)" and not has_phys:
                badge_main = "REVIEW REQUIRED"
                badge_sub = "(Evidence Pending)"
                ev_text = "Physical verification count sheets and rotational verification reports not uploaded; physical existence and condition unverified from source files."
            elif clause_key == "Clause 3(i)(c)" and not has_deeds:
                badge_main = "REVIEW REQUIRED"
                badge_sub = "(Evidence Pending)"
                ev_text = "Title deeds and property registration certificates not uploaded in engagement documents; title deed custody unverified."
            elif clause_key == "Clause 3(i)(e)":
                badge_main = "REVIEW REQUIRED"
                badge_sub = "(Evidence Pending)"
                ev_text = "Benami property statutory declarations not uploaded; pending formal management representation letter."
            else:
                db_c = caro_db_clauses.get(clause_key)
                if not db_c:
                    base_clause = re.sub(r'\([a-z0-9]+\)$', '', clause_key)
                    db_c = caro_db_clauses.get(base_clause)

                if db_c:
                    ev_text = db_c.auditor_remarks or ev_fallback
                    status_raw = db_c.compliance_status
                    if status_raw in ['COMPLIANT', 'CLEARED', 'VERIFIED']:
                        badge_main = status_raw
                        badge_sub = "(Verified Orderly)" if status_raw == 'COMPLIANT' else ("(Nil Violations)" if status_raw == 'CLEARED' else "(Records Checked)")
                    elif status_raw in ['REVIEW_REQUIRED', 'PENDING_DOCS']:
                        badge_main = "REVIEW REQUIRED"
                        badge_sub = "(Evidence Pending)"
                    elif status_raw == 'REPORTED':
                        badge_main = "REPORTED"
                        badge_sub = "(Disclosed in Report)"
                    elif status_raw in ['NOT_VERIFIED', 'NON_COMPLIANT']:
                        badge_main = "NON-COMPLIANT" if status_raw == 'NON_COMPLIANT' else "NOT VERIFIED"
                        badge_sub = "(Statutory Deviation)" if status_raw == 'NON_COMPLIANT' else "(Source Missing)"
                    elif status_raw == 'EXEMPT':
                        badge_main = "EXEMPT"
                        badge_sub = "(Not Applicable)"
                else:
                    badge_main = "REVIEW REQUIRED"
                    badge_sub = "(Evidence Pending)"
                    ev_text = "Supporting documentation not provided in uploaded records; pending independent CA inspection."

            color_code = '#16a34a' if badge_main in ['COMPLIANT', 'CLEARED', 'VERIFIED'] else ('#dc2626' if badge_main in ['NON-COMPLIANT', 'REPORTED'] else ('#d97706' if 'REVIEW' in badge_main else '#64748b'))
            badge_html = f"<b>{badge_main}</b><br/><font color='{color_code}' size=5.5>{badge_sub}</font>"

            caro_rows.append([
                p_cell(f"<b>{ref}</b>", td_bold_style),
                p_cell(focus, td_stat_style),
                p_cell(ev_text, td_stat_style),
                p_cell(badge_html, td_stat_center)
            ])

        t_caro = Table(caro_rows, colWidths=[110, 105, 235, 90])
        t_caro.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b132b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_caro)

        # =========================================================================
        # PAGE 5: TAX AUDIT FORM 3CD, SUBLEDGER RECONCILIATIONS & AJEs
        # =========================================================================
        elements.append(PageBreak())

        elements.append(Paragraph("<b>5. Tax Audit (Form 3CD), Subledger Reconciliations & Adjusting Entries (AJE)</b>", h2_style))
        elements.append(Paragraph(
            "<b>STATUTORY TAX AUDIT SCRUTINY PURSUANT TO SECTION 44AB OF THE INCOME TAX ACT, 1961</b>",
            subtitle_style
        ))

        # 5A. Form 3CD Key Clauses
        elements.append(Paragraph("<b>5A. Tax Audit Form 3CD Clauses (Section 44AB)</b>", h3_style))
        form3cd_db = {c.clause_number: c for c in clauses_qs.filter(form_type='FORM_3CD')}

        has_daybook = engagement.documents.filter(document_type__in=['DAYBOOK', 'CASH_BOOK']).exists()
        c21d_status = "REVIEW REQUIRED"
        c21d_sub = "(Independent Evidence Review Pending)"
        c21d_ev = (
            "Independent Evidence Review Pending: Daybook is available for auditor review; completeness, primary vouchers, exemptions, and statutory treatment have not been verified."
            if has_daybook else
            "Independent Evidence Review Pending: Daybook cash vouchers are not uploaded; statutory verification is pending."
        )

        has_subledger = (
            engagement.documents.filter(document_type='SUBLEDGER_AGING').exists()
            or ('msme_records' in sec_g and len(sec_g.get('msme_records', [])) > 0)
            or ('payables_count' in sec_g and int(sec_g.get('payables_count', 0)) > 0)
        )
        c22_status = "REPORTED" if has_subledger else "REVIEW REQUIRED"
        c22_sub = "(Schedule Annexed)" if has_subledger else "(Evidence Pending / Subledger Not Uploaded)"
        c22_ev = (
            "Scrutiny of trade payables aging schedule for outstanding dues to Micro and Small Enterprises exceeding statutory 45/15 days."
            if has_subledger else
            "Subledger vendor aging schedule not uploaded; verification of Section 43B(h) compliance pending vendor registration status data."
        )

        f3cd_clauses_data = [
            ("Form 3CD Clause 21(d)", "Section 40A(3) Cash Scrutiny", c21d_ev, c21d_status, c21d_sub),
            ("Form 3CD Clause 22", "MSMED Act Section 43B(h)", c22_ev, c22_status, c22_sub),
            ("Form 3CD Clause 26", "Section 43B Statutory Liabilities",
             "Verification of pre-existing liability payments and timely deposit of PF, ESI, GST, and Bonus on or before due date of filing ITR.",
             "REVIEW REQUIRED", "(Evidence Pending)"),
            ("Form 3CD Clause 34", "TDS / TCS Compliance",
             "Scrutiny of tax deduction at source compliance under Chapter XVII-B, challan reconciliation, and Form 26Q / 27Q quarterly returns.",
             "REVIEW REQUIRED", "(Evidence Pending)")
        ]

        f3cd_rows = [
            [p_head("Form 3CD Clause", th_style), p_head("Tax Audit Subject", th_style),
             p_head("Audit Verification Procedure & Evidence", th_style), p_head("Tax Audit Status", th_center_style)]
        ]
        for ref, focus, ev_fallback, badge_main, badge_sub in f3cd_clauses_data:
            db_c = form3cd_db.get(ref.replace("Form 3CD ", ""))
            if db_c:
                ev_text = db_c.auditor_remarks or ev_fallback
                status_raw = db_c.compliance_status
                if status_raw in ['COMPLIANT', 'CLEARED', 'VERIFIED', 'REPORTED']:
                    badge_main = status_raw
                    badge_sub = "(Nil Violations)" if status_raw == 'CLEARED' else ("(Schedule Annexed)" if status_raw == 'REPORTED' else "(In Order)")
                elif status_raw in ['REVIEW_REQUIRED', 'NOT_VERIFIED', 'PENDING_INSPECTION']:
                    badge_main = "REVIEW REQUIRED"
                    if not badge_sub:
                        badge_sub = "(Evidence Pending)"
                else:
                    badge_main = "REVIEW REQUIRED"
                    if not badge_sub:
                        badge_sub = "(Evidence Pending)"
            else:
                ev_text = ev_fallback
                if badge_main not in ['CLEARED', 'REPORTED']:
                    badge_main = "REVIEW REQUIRED"
                    if not badge_sub:
                        badge_sub = "(Evidence Pending)"

            color_code = '#16a34a' if badge_main in ['COMPLIANT', 'CLEARED', 'VERIFIED', 'REPORTED'] else '#d97706'
            badge_html = f"<b>{badge_main}</b><br/><font color='{color_code}' size=5.5>{badge_sub}</font>"

            f3cd_rows.append([
                p_cell(f"<b>{ref}</b>", td_bold_style),
                p_cell(focus, td_stat_style),
                p_cell(ev_text, td_stat_style),
                p_cell(badge_html, td_stat_center)
            ])

        t_f3cd = Table(f3cd_rows, colWidths=[105, 95, 215, 125])
        t_f3cd.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_f3cd)
        elements.append(Spacer(1, 3))

        # 5B. MSME Overdue Payables Scrutiny (Section 43B(h))
        elements.append(Paragraph("<b>5B. MSMED Act Section 43B(h) Overdue Payables Scrutiny</b>", h3_style))
        tb_msme_amt = Decimal(str(sec_g.get('tb_msme_trade_payables', '0.00')))
        tb_other_amt = Decimal(str(sec_g.get('tb_other_trade_payables', '0.00')))
        tb_tot_pay = tb_msme_amt + tb_other_amt if (tb_msme_amt + tb_other_amt) > 0 else Decimal(str(sec_c.get('trade_payables', '0.00')))
        msme_inv_cnt = sec_g.get('msme_total_invoices_count', 0)
        msme_inv_total = Decimal(str(sec_g.get('msme_total_outstanding', '0.00')))
        msme_overdue_cnt = sec_g.get('msme_overdue_count', 0)
        msme_disallow = Decimal(str(sec_g.get('msme_overdue_section_43bh_total', '0.00')))
        subledger_tot = Decimal(str(sec_g.get('subledger_total_trade_payables', '0.00')))
        pay_variance = Decimal(str(sec_g.get('subledger_to_control_payables_variance', '0.00')))
        pay_count = sec_g.get('payables_count', 0)

        msme_rows = [
            [p_head("MSME & Trade Payables Parameter", th_style), p_head("Value / Count", th_style), p_head("Statutory Audit Observation & Tax Impact", th_style)],
            [p_cell("Total Trade Payables (TB Control Account)", td_bold_style), p_cell(fmt_curr(tb_tot_pay)), p_cell(f"Control account ledger balance: MSME Dues {fmt_curr(tb_msme_amt)} | Other Payables {fmt_curr(tb_other_amt)}")],
            [p_cell("Vendor Subledger Ageing Tracked Total", td_bold_style), p_cell(fmt_curr(subledger_tot)), p_cell(f"{pay_count} Tracked Invoices (including {msme_inv_cnt} MSME invoices totaling {fmt_curr(msme_inv_total)})")],
            [p_cell("Control-to-Subledger Reconciliation", td_bold_style), p_cell(fmt_curr(pay_variance)), p_cell(
                f"REVIEW REQUIRED: Variance of {fmt_curr(pay_variance)} vs subledger schedule; SA 505 external balance confirmations recommended."
                if pay_variance > Decimal('1.00')
                else "Control account fully reconciles with vendor subledger schedule."
            )],
            [p_cell("Overdue MSME Invoices (>45 Days)", td_bold_style), p_cell(f"{msme_overdue_cnt} Invoices"), p_cell("Exceeds 45-day statutory payment window under Section 15 of MSMED Act")],
            [p_cell("Section 43B(h) Disallowance Pool", td_bold_style), p_cell(fmt_curr(msme_disallow, force_zero=True)), p_cell("Mandatory disallowance: Added back to taxable income in Form 3CD / ITR-6")],
            [p_cell("Form 3CD Clause 22 Status", td_bold_style), p_cell("REPORTED (Schedule Annexed)" if msme_inv_cnt > 0 else "REVIEW REQUIRED (Invoices Pending)"), p_cell("Detailed invoice-by-invoice MSME schedule annexed to Tax Audit Report")]
        ]
        t_msme = Table(msme_rows, colWidths=[180, 130, 230])
        t_msme.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.0),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_msme)
        elements.append(Spacer(1, 2))

        # 5C. Bank Reconciliation Statement (BRS)
        elements.append(Paragraph("<b>5C. Bank Reconciliation Statement (BRS / Passbook Scrutiny)</b>", h3_style))
        recon_dtls = sec_f.get('bank_recon_details') or {}
        bk_cash = Decimal(str(recon_dtls.get('balance_per_books') or sec_c.get('cash_and_bank_balances', 0)))
        bk_stmt = Decimal(str(recon_dtls.get('balance_per_statement') or bk_cash))
        bk_timing = Decimal(str(recon_dtls.get('timing_differences_amount') or '0.00'))
        bk_diff = Decimal(str(recon_dtls.get('unreconciled_difference') or '0.00'))
        bk_unmatched = recon_dtls.get('unmatched_items') or []
        bk_status = recon_dtls.get('status') or sec_b.get('reconciliation_status', 'BALANCED')

        stale_cnt = recon_dtls.get('stale_cheques_count', 0)
        stale_amt = Decimal(str(recon_dtls.get('stale_cheques_amount', '0.00')))
        valid_timing_cnt = recon_dtls.get('valid_timing_count', 0)
        valid_timing_amt = Decimal(str(recon_dtls.get('valid_timing_amount', '0.00')))
        dir_cr = Decimal(str(recon_dtls.get('direct_credits_by_bank', '0.00')))
        dir_dr = Decimal(str(recon_dtls.get('direct_debits_by_bank', '0.00')))

        if bk_diff > Decimal('0.00') or bk_status == 'REVIEW_REQUIRED' or stale_cnt > 0:
            brs_badge = f"<b>REVIEW REQUIRED</b><br/><font color='#dc2626' size=5.5>({stale_cnt} Stale Cheques / Unresolved)</font>" if stale_cnt > 0 else "<b>REVIEW REQUIRED</b><br/><font color='#dc2626' size=5.5>(Variance Unresolved)</font>"
        else:
            brs_badge = "<b>BALANCED</b><br/><font color='#16a34a' size=5.5>(Reconciled)</font>"

        brs_rows = [
            [p_head("Reconciliation Head", th_style), p_head("Amount (₹)", th_right_style), p_head("Verification Status & Statutory Observation", th_style)],
            [p_cell("Balance as per General Ledger (Cashbook)", td_bold_style), p_cell(fmt_curr(bk_cash), td_right_style), p_cell("Ledger-to-TB arithmetic compared; external bank evidence review pending")],
            [p_cell("Add: Unpresented Cheques / Timing Differences (<90 Days)", td_indent_style), p_cell(fmt_curr(valid_timing_amt, force_zero=True), td_right_style), p_cell(f"{valid_timing_cnt} Cheques in ordinary clearing cycle")],
            [p_cell("Add: Direct Credits in Bank (Receipts not in GL)", td_indent_style), p_cell(fmt_curr(dir_cr, force_zero=True), td_right_style), p_cell("Customer remittances recorded directly in bank statement")],
            [p_cell("Less: Direct Debits / Bank Charges not in GL", td_indent_style), p_cell(fmt_curr(dir_dr, force_zero=True), td_right_style), p_cell("Bank charges / auto-debits pending journalization")],
            [p_cell("Less: Stale Cheques Unpresented (>90 Days)", td_indent_style), p_cell(fmt_curr(stale_amt, force_zero=True), td_right_style), p_cell(f"{stale_cnt} Cheques stale under NI Act Sec 138; requires reversal")],
            [p_cell("<b>Balance as per Bank Statement / Passbook</b>", td_bold_style), p_cell(fmt_curr(bk_stmt), td_right_bold_style), p_cell("Corroborated against external bank statement")],
            [p_cell("Net Unreconciled Variance", td_bold_style), p_cell(fmt_curr(bk_diff, force_zero=True), td_right_bold_style), p_cell(brs_badge, td_stat_center)]
        ]
        t_brs = Table(brs_rows, colWidths=[240, 150, 150])
        t_brs.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.0),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_brs)

        if bk_unmatched:
            elements.append(Spacer(1, 2))
            unmatched_rows = [
                [p_head("Date", th_style), p_head("Source", th_style), p_head("Ref Number", th_style),
                 p_head("Particulars / Description", th_style), p_head("Amount (₹)", th_right_style), p_head("Classification", th_center_style)]
            ]
            for u in bk_unmatched[:2]:
                unmatched_rows.append([
                    p_cell(u.get('item_date', '-')),
                    p_cell(u.get('source_type', 'BANK')),
                    p_cell(u.get('reference_number', '-')),
                    p_cell(u.get('description', '-')[:45]),
                    p_cell(fmt_curr(u.get('amount', '0.00')), td_right_style),
                    p_cell(u.get('timing_category', 'UNMATCHED')[:18], td_center_style)
                ])
            t_unm = Table(unmatched_rows, colWidths=[65, 75, 75, 175, 80, 70])
            t_unm.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#475569')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
                ('TOPPADDING', (0, 0), (-1, -1), 1.0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 1.0),
                ('LEFTPADDING', (0, 0), (-1, -1), 3),
                ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ]))
            elements.append(t_unm)
        elements.append(Spacer(1, 2))

        # 5D. Fixed Asset Register & Dual Depreciation Analysis
        elements.append(Paragraph("<b>5D. Fixed Asset Register (FAR) & Dual Depreciation Analysis</b>", h3_style))
        dep_var = Decimal(str(sec_g.get('depreciation_variance', 0)))
        fa_count = sec_g.get('fixed_assets_count', 0)
        fa_var_count = sec_g.get('asset_wise_variance_count', 0)
        fa_sched = sec_g.get('assets_schedule') or []
        tb_dep = Decimal(str(sec_g.get('tb_depreciation_recorded', '0.00')))
        far_dep = Decimal(str(sec_g.get('far_depreciation_recorded', '0.00')))
        sch_ii_dep = Decimal(str(sec_g.get('schedule_ii_recalculated_depreciation', '0.00')))

        if fa_sched:
            far_sched_rows = [
                [p_head("Asset Code & Name", th_style), p_head("Category", th_style), p_head("In-Service", th_center_style),
                 p_head("Cost (₹)", th_right_style), p_head("Life / Method", th_center_style),
                 p_head("Booked (₹)", th_right_style), p_head("Sch II (₹)", th_right_style), p_head("Variance (₹)", th_right_style)]
            ]
            for a in fa_sched[:3]:
                far_sched_rows.append([
                    p_cell(f"<b>{a.get('asset_id')}</b><br/>{a.get('asset_name')}", td_stat_style),
                    p_cell(a.get('category'), td_stat_style),
                    p_cell(a.get('acquisition_date'), td_stat_center),
                    p_cell(fmt_curr(a.get('cost')), td_right_style),
                    p_cell(f"{a.get('useful_life_years')} Yrs<br/>SLM", td_stat_center),
                    p_cell(fmt_curr(a.get('booked_depreciation')), td_right_style),
                    p_cell(fmt_curr(a.get('recalculated_depreciation')), td_right_style),
                    p_cell(fmt_curr(a.get('depreciation_variance')), td_right_bold_style)
                ])
            # Totals summary row
            far_sched_rows.append([
                p_cell(f"<b>TOTAL ({fa_count} ASSETS)</b>", td_bold_style),
                p_cell(""),
                p_cell(""),
                p_cell(fmt_curr(sec_g.get('fixed_assets_gross_block', 0)), td_right_bold_style),
                p_cell(""),
                p_cell(fmt_curr(sec_g.get('asset_wise_booked_depreciation', 0)), td_right_bold_style),
                p_cell(fmt_curr(sec_g.get('schedule_ii_book_depreciation', 0)), td_right_bold_style),
                p_cell(fmt_curr(dep_var), td_right_bold_style)
            ])
            t_far = Table(far_sched_rows, colWidths=[120, 75, 55, 65, 60, 55, 55, 55])
        else:
            far_rows = [
                [p_head("Fixed Asset Parameter", th_style), p_head("Calculated Amount (₹)", th_right_style), p_head("Statutory Audit Observation", th_style)],
            [p_cell("Total Fixed Assets Tracked in FAR", td_bold_style), p_cell(f"{fa_count} Units", td_right_style), p_cell("Asset register calculations are provisional; auditor review pending")],
            [p_cell("Asset Gross Block (Capitalized Cost)", td_bold_style), p_cell(fmt_curr(sec_g.get('fixed_assets_gross_block', 0)), td_right_style), p_cell("Gross block sourced from uploaded records; invoices not verified")],
                [p_cell("Schedule II Book Depreciation (SLM)", td_bold_style), p_cell(fmt_curr(sec_g.get('schedule_ii_book_depreciation', 0)), td_right_style), p_cell("Companies Act 2013 useful lives applied")],
                [p_cell("Section 32 Tax Depreciation (IT Act)", td_bold_style), p_cell(fmt_curr(sec_g.get('section_32_tax_depreciation', 0)), td_right_style), p_cell("Income Tax Act 1961 Block rates (Form 3CD)")],
                [p_cell("Depreciation Recalculation Variance", td_bold_style), p_cell(fmt_curr(dep_var), td_right_bold_style), p_cell(
                    f"Variance of ₹{dep_var:,.2f} identified across {fa_var_count} asset items vs booked depreciation; Adjusting Entry (AJE) posted"
                    if dep_var > Decimal('0.00')
                    else "Depreciation fully reconciled with general ledger; zero variance noted."
                )]
            ]
            t_far = Table(far_rows, colWidths=[180, 130, 230])

        t_far.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.0),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_far)
        elements.append(Spacer(1, 2))

        # 5E. Audit Exceptions & Proposed Adjusting Journal Entries (AJE)
        elements.append(Paragraph("<b>5E. Audit Exceptions & Proposed Adjusting Journal Entries (AJE)</b>", h3_style))
        ajes = engagement.adjustments.all()
        aje_rows = [
            [p_head("AJE Ref", th_style), p_head("Debit Account", th_style), p_head("Credit Account", th_style),
             p_head("Amount (₹)", th_right_style), p_head("Accounting Basis", th_style), p_head("Posting Status", th_center_style)]
        ]
        if ajes.exists():
            seen_aje_keys = set()
            for a in ajes:
                entries = a.journal_entries or []
                dr_acc = next((e['account'] for e in entries if Decimal(str(e.get('debit', 0))) > 0), "Depreciation Expense (P&L)")
                cr_acc = next((e['account'] for e in entries if Decimal(str(e.get('credit', 0))) > 0), "Accumulated Depreciation (PPE)")
                aje_key = (dr_acc, cr_acc, str(a.total_debit))
                if aje_key in seen_aje_keys:
                    continue
                seen_aje_keys.add(aje_key)
                st_aje = "POSTED (To Ledger)" if a.is_posted else ("APPROVED (Pending Post)" if a.status == 'APPROVED_BY_PARTNER' else "PROPOSED (Pending Sign-Off)")
                color_st = '#16a34a' if a.is_posted else ('#2563eb' if 'APPROVED' in st_aje else '#d97706')
                badge_aje = f"<b>{st_aje.split()[0]}</b><br/><font color='{color_st}' size=5.5>{st_aje[len(st_aje.split()[0]):].strip()}</font>"
                aje_rows.append([
                    p_cell(f"<b>{a.adjustment_number}</b>", td_bold_style),
                    p_cell(dr_acc),
                    p_cell(cr_acc),
                    p_cell(fmt_curr(a.total_debit), td_right_style),
                    p_cell(a.reason[:80] + ('...' if len(a.reason) > 80 else '')),
                    p_cell(badge_aje, td_stat_center)
                ])
                if len(seen_aje_keys) >= 3:
                    break
        else:
            if dep_var > Decimal('0.00'):
                aje_rows.append([
                    p_cell("<b>AJE-01</b>", td_bold_style),
                    p_cell("Depreciation Expense (P&L)"),
                    p_cell("Accumulated Depreciation (PPE)"),
                    p_cell(fmt_curr(dep_var), td_right_style),
                    p_cell("Schedule II SLM useful life recalculation variance"),
                    p_cell("<b>PROPOSED</b><br/><font color='#d97706' size=5.5>(Pending Sign-Off)</font>", td_stat_center)
                ])
            elif pay_variance > Decimal('1.00') or bk_diff > Decimal('1.00'):
                diff_amt = max(pay_variance, bk_diff)
                diff_desc = f"Payables variance ({fmt_curr(pay_variance)})" if pay_variance > Decimal('1.00') else f"Bank recon variance ({fmt_curr(bk_diff)})"
                aje_rows.append([
                    p_cell("<b>AJE-REQ</b>", td_bold_style),
                    p_cell("Reconciliation Suspense Account"),
                    p_cell("Control Account Adjustment"),
                    p_cell(fmt_curr(diff_amt), td_right_style),
                    p_cell(f"{diff_desc} requires SA 505 external confirmation and adjusting entry."),
                    p_cell("<b>REVIEW REQUIRED</b><br/><font color='#dc2626' size=5.5>(Action Needed)</font>", td_stat_center)
                ])
            else:
                aje_rows.append([
                    p_cell("<b>AJE-NIL</b>", td_bold_style),
                    p_cell("N/A (Books in Balance)"),
                    p_cell("N/A (Books in Balance)"),
                    p_cell("₹0.00", td_right_style),
                    p_cell("All primary books reconciled with zero unadjusted material exceptions."),
                    p_cell("<b>CLEARED</b><br/><font color='#16a34a' size=5.5>(Zero Variances)</font>", td_stat_center)
                ])

        t_aje = Table(aje_rows, colWidths=[50, 115, 120, 75, 110, 70])
        t_aje.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
            ('TOPPADDING', (0, 0), (-1, -1), 1.2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))
        elements.append(t_aje)

        # =========================================================================
        # PAGE 6: INDEPENDENT STATUTORY AUDITOR'S REPORT & PHYSICAL SIGN-OFF
        # =========================================================================
        elements.append(PageBreak())

        elements.append(Paragraph("<b>6. Independent Statutory Auditor's Report (SA 700 / SA 705)</b>", h2_style))
        elements.append(Paragraph("<b>INDEPENDENT STATUTORY AUDITOR'S REPORT</b>", title_style))
        elements.append(Paragraph(
            f"<b>To the Members of {rep_data['company_name']}</b><br/>"
            "<b>Report on the Audit of the Financial Statements</b>",
            h3_style
        ))

        # Formal Audit Opinion
        if is_final:
            opinion_text = (
                f"<b>Opinion:</b> We have audited the accompanying financial statements of <b>{rep_data['company_name']}</b> "
                f"(\"the Company\"), which comprise the Balance Sheet as at March 31, {end_cal_year}, "
                f"the Statement of Profit and Loss for the year then ended, and notes to the financial statements, including a summary of significant "
                f"accounting policies and other explanatory information.<br/><br/>"
                f"In our opinion and to the best of our information and according to the explanations given to us, the aforesaid financial statements "
                f"give the information required by the Companies Act, 2013 (\"the Act\") in the manner so required and give a true and fair view in conformity "
                f"with the accounting principles generally accepted in India, of the state of affairs of the Company as at March 31, {end_cal_year}, "
                f"and its profit/loss for the year ended on that date."
            )
            basis_text = (
                "<b>Basis for Opinion:</b> We conducted our audit in accordance with the Standards on Auditing (SAs) specified under section 143(10) of "
                "the Act. Our responsibilities under those Standards are further described in the <i>Auditor's Responsibilities for the Audit of the Financial "
                "Statements</i> section of our report. We are independent of the Company in accordance with the Code of Ethics issued by the Institute of "
                "Chartered Accountants of India ('ICAI') together with the ethical requirements that are relevant to our audit of the financial statements "
                "under the provisions of the Act and the Rules thereunder, and we have fulfilled our other ethical responsibilities in accordance with these "
                "requirements and the Code of Ethics. We believe that the audit evidence we have obtained is sufficient and appropriate to provide a basis for our opinion."
            )
        else:
            opinion_text = (
                "<b>DRAFT AUDIT OPINION / PENDING INDEPENDENT CA SIGN-OFF:</b><br/>"
                f"This document is an automated draft audit file compiled by Captrix Engine for substantive review and examination by the Engagement Partner "
                f"for <b>{rep_data['company_name']}</b> for the financial period ended March 31, {end_cal_year}. "
                "In strict compliance with Standards on Auditing (SA 700 / SA 705) and ICAI statutory directives, "
                "<b>no statutory audit opinion ('True and Fair View') is expressed herein</b> prior to completion of mandatory partner review, "
                "physical verification of assets, and generation of a verified ICAI UDIN on udin.icai.org."
            )
            basis_text = (
                "<b>Basis for Draft Workpaper Compilation:</b> Substantive audit procedures, cross-document reconciliation, and Schedule III "
                "mathematical checks have been executed against available digital books of account. Physical asset verification, external "
                "debtor/creditor balance confirmations, and portal reconciliations remain subject to independent verification by the Statutory Auditor."
            )
        elements.append(Paragraph(opinion_text, body_style))
        elements.append(Spacer(1, 3))

        # Basis for Opinion
        elements.append(Paragraph(basis_text, body_style))
        elements.append(Spacer(1, 3))

        # Do not emit first-person statutory representations in a draft workpaper.
        if is_final:
            legal_text = (
                "<b>Report on Other Legal and Regulatory Requirements:</b> As required by Section 143(3) of the Act, the signing auditor's "
                "final representations must be completed and approved through the authorized engagement process. The final report must be "
                "reviewed against the applicable statutory requirements and supporting evidence before issue."
            )
        else:
            legal_text = (
                "<b>Draft compliance review — not an auditor's representation:</b> This automated workpaper does not state that the auditor "
                "has obtained all information, that statutory books or accounting standards have been independently verified, or that CARO "
                "requirements have been satisfied. Refer to the clause-level evidence matrix for items marked REVIEW REQUIRED or EVIDENCE MISSING. "
                "A qualified practicing CA must perform and document the applicable procedures before any statutory report is issued."
            )
        elements.append(Paragraph(legal_text, body_style))
        elements.append(Spacer(1, 4))

        # 7. Physical Sign-Off Box & Seal
        elements.append(Paragraph("<b>7. Statutory Auditor Official Sign-Off & Physical Signature</b>", h2_style))
        stamp_path = os.path.join(os.path.dirname(__file__), 'assets', 'Stamp.png')
        if not os.path.exists(stamp_path):
            alt_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))), 'frontend', 'src', 'assets', 'Stamp.png')
            if os.path.exists(alt_path):
                stamp_path = alt_path

        stamp_flowable = None
        if os.path.exists(stamp_path):
            try:
                stamp_flowable = Image(stamp_path, width=75, height=75)
            except Exception:
                stamp_flowable = None

        lead_partner = "[Pending Final CA Partner Sign-Off]"
        firm_name = "[Statutory Audit Firm — To be designated at final sign-off]"
        mem_no = "[Pending Final Partner Authorization]"
        frn_text = "[Firm Registration No. Pending Sign-Off]"
        udin_text = "[Pending Generation on Authorized Partner Sign-Off via udin.icai.org]"
        sign_date = "[Pending Sign-Off Date]"
        sign_place = "[Pending Sign-Off Location]"
        status_badge = "DRAFT WORKPAPER — PENDING INDEPENDENT CA REVIEW"
        stamp_placeholder = "<b>[OFFICIAL CA SEAL / STAMP<br/>Required at Authorized Sign-off]</b>"

        if is_final:
            fin_meta = getattr(engagement, 'finalization_metadata', {}) or {}
            partner_user = engagement.lead_partner or engagement.finalized_by
            if partner_user:
                lead_partner = f"{partner_user.first_name} {partner_user.last_name}".strip() or partner_user.username
                profile = getattr(partner_user, 'profile', None)
                if profile:
                    firm_name = profile.firm_name or "[Firm Name Required on Sign-off]"
                    mem_no = profile.membership_number or "[Membership No. Required on Sign-off]"
                    frn_text = getattr(profile, 'firm_registration_number', getattr(profile, 'frn', '')) or "[FRN Required]"

            # Finalization metadata takes precedence
            if fin_meta.get('ca_name'):
                lead_partner = fin_meta['ca_name']
            if fin_meta.get('ca_firm_no'):
                frn_text = fin_meta['ca_firm_no']
                firm_name = fin_meta.get('firm_name') or f"Firm Reg. No: {fin_meta['ca_firm_no']}"
            if fin_meta.get('ca_member_no'):
                mem_no = fin_meta['ca_member_no']

            udin_text = getattr(engagement, 'udin', '') or fin_meta.get('udin', '') or "[UDIN to be generated via udin.icai.org upon final sign-off]"
            sign_date = engagement.finalized_at.strftime('%d-%b-%Y') if engagement.finalized_at else datetime.now().strftime('%d-%b-%Y')
            sign_place = "India"
            status_badge = "FINAL CERTIFIED AUDIT REPORT"

        sig_table_data = [
            [
                Paragraph(
                    f"<b>For & On Behalf of:</b><br/>"
                    f"<b>{firm_name}</b><br/>"
                    f"Chartered Accountants &bull; Firm Registration No (FRN): {frn_text}<br/><br/>"
                    f"<b>Manual Signature:</b> ____________________________________________<br/>"
                    f"<font size=6.5 color='#64748b'><i>({'Statutory Auditor must sign by hand upon completion of independent review' if not is_final else 'Authorized Senior Audit Partner Sign-off'})</i></font><br/><br/>"
                    f"<b>CA. {lead_partner}</b>{', FCA' if is_final else ''}<br/>"
                    f"Senior Audit Partner<br/>"
                    f"<b>ICAI Membership No:</b> {mem_no}<br/>"
                    f"<b>UDIN:</b> {udin_text}<br/>"
                    f"<b>Signing Date:</b> {sign_date}<br/>"
                    f"<b>Place of Signing:</b> {sign_place}<br/>"
                    f"<b>Audit File Status:</b> {status_badge}",
                    body_style
                ),
                stamp_flowable if (stamp_flowable and is_final) else Paragraph(stamp_placeholder, body_style)
            ]
        ]
        t_sig = Table(sig_table_data, colWidths=[380, 160])
        t_sig.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (1, 0), (1, 0), 'CENTER'),
            ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#0F172A')),
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
        ]))
        elements.append(t_sig)
        elements.append(Spacer(1, 4))
        elements.append(Paragraph(rep_data['section_n']['statutory_auditor_disclaimer'], disclaimer_style))

        doc.build(elements, canvasmaker=NumberedCanvas)
        pdf_bytes = buffer.getvalue()
        buffer.close()
        return pdf_bytes

    @classmethod
    def export_consolidated_excel(cls, engagement) -> bytes:
        """
        Generates comprehensive 11-sheet statutory audit Excel workbook conforming to
        Schedule III Division I and ICAI Standards on Auditing.
        Includes full formulas, reconciled balance sheet and P&L statements,
        authoritative trial balance footing, enriched BRS and cross-reconciliations,
        and full granular asset, debtor, creditor, and MSME 43B(h) schedules.
        """
        if not isinstance(engagement, Engagement):
            engagement = Engagement.objects.get(id=engagement)
        rep_data = ConsolidatedAuditReportBuilder.build_report(engagement)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)  # Remove default blank sheet

        header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="0B132B", end_color="0B132B", fill_type="solid")
        sec_header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        title_font = Font(name="Calibri", size=13, bold=True, color="0B132B")
        bold_font = Font(name="Calibri", size=10, bold=True)
        regular_font = Font(name="Calibri", size=9.5)

        border = Border(
            left=Side(style='thin', color='CBD5E1'),
            right=Side(style='thin', color='CBD5E1'),
            top=Side(style='thin', color='CBD5E1'),
            bottom=Side(style='thin', color='CBD5E1')
        )
        top_thin_bottom_double = Border(
            left=Side(style='thin', color='CBD5E1'),
            right=Side(style='thin', color='CBD5E1'),
            top=Side(style='thin', color='0F172A'),
            bottom=Side(style='double', color='0F172A')
        )

        def style_header_row(ws, row_idx, col_count, fill=header_fill):
            for col in range(1, col_count + 1):
                cell = ws.cell(row=row_idx, column=col)
                cell.font = header_font
                cell.fill = fill
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        def autofit(ws):
            for col in ws.columns:
                max_len = 0
                for cell in col:
                    v_str = str(cell.value or '')
                    if '\n' in v_str:
                        v_str = max(v_str.split('\n'), key=len)
                    max_len = max(max_len, len(v_str))
                col_letter = get_column_letter(col[0].column)
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 11), 60)

        # Evaluate Report Integrity Gate
        from .integrity_gate import ReportIntegrityGateService
        gate_result = ReportIntegrityGateService.evaluate_integrity(engagement)
        can_sign = gate_result.get('is_ready_for_final_issue', False)
        is_final = bool(engagement.is_finalized and can_sign)
        blockers = gate_result.get('blockers', [])

        # =========================================================================
        # TAB 1: Cover
        # =========================================================================
        ws_cover = wb.create_sheet(title="Cover")
        if is_final:
            ws_cover["B2"] = "CAPTRIX — CONSOLIDATED AUDIT REPORT [FINAL CERTIFIED]"
            ws_cover["B2"].font = Font(name="Calibri", size=16, bold=True, color="166534")
        else:
            ws_cover["B2"] = "CAPTRIX — CONSOLIDATED AUDIT REPORT [DRAFT AUDIT FILE]"
            ws_cover["B2"].font = Font(name="Calibri", size=16, bold=True, color="B91C1C")
            ws_cover["B3"] = "PENDING INDEPENDENT CA REVIEW & STATUTORY AUTHORIZATION"
            ws_cover["B3"].font = Font(name="Calibri", size=11, italic=True, color="7F1D1D")

        status_text = "COMPLETED / FINALIZED (CA CERTIFIED)" if is_final else "DRAFT / UNFINALIZED — AUDIT REVIEW REQUIRED"
        opinion_text = "FINAL STATUTORY OPINION (True and Fair View)" if is_final else "DRAFT — PENDING INDEPENDENT CA REVIEW & UDIN"
        gate_verdict = "PASSED (Zero Blocker Exceptions)" if can_sign else f"BLOCKED ({len(blockers)} Statutory Integrity Blocker(s))"

        cover_data = [
            ("Company Name", rep_data['company_name']),
            ("Corporate Identity Number (CIN)", rep_data['section_a']['cin']),
            ("Permanent Account Number (PAN)", rep_data['section_a']['pan']),
            ("Engagement Title", rep_data['section_a'].get('engagement_title', engagement.title)),
            ("Engagement Type", rep_data['section_a']['engagement_type']),
            ("Financial Year", rep_data['financial_year']),
            ("Report Generation Date", rep_data['generated_at']),
            ("Lead Audit Partner", engagement.lead_partner.username if engagement.lead_partner else "Authorized Partner (FCA)"),
            ("Engagement Status", status_text),
            ("Statutory Opinion Status", opinion_text),
            ("Report Integrity Gate", gate_verdict),
        ]
        if not is_final and blockers:
            cover_data.append(("Active Integrity Blockers", "; ".join(blockers[:2])))

        for r_idx, (k, v) in enumerate(cover_data, start=4):
            c1 = ws_cover.cell(row=r_idx, column=2, value=k)
            c1.font = Font(name="Calibri", size=11, bold=True)
            c1.border = border
            c2 = ws_cover.cell(row=r_idx, column=3, value=v)
            c2.font = Font(name="Calibri", size=11)
            c2.border = border

        disclaimer_row = len(cover_data) + 6
        ws_cover.cell(row=disclaimer_row, column=2, value="STATUTORY NOTICE & DISCLAIMER:").font = Font(name="Calibri", size=11, bold=True)
        ws_cover.cell(row=disclaimer_row + 1, column=2, value=rep_data['section_n']['statutory_auditor_disclaimer'])
        autofit(ws_cover)

        # =========================================================================
        # TAB 2: Executive Summary
        # =========================================================================
        ws_sum = wb.create_sheet(title="Executive Summary")
        ws_sum["A1"] = f"EXECUTIVE SUMMARY: {rep_data['company_name']}"
        ws_sum["A1"].font = title_font
        ws_sum["A2"] = f"Financial Year: {rep_data['financial_year']} | Generated: {rep_data['generated_at']}"

        brs_unmatched = rep_data['section_b'].get('bank_reconciliation_unmatched_count', 0)
        brs_var = rep_data['section_b'].get('bank_reconciliation_unreconciled_difference', '0.00')
        brs_detail = f"{rep_data['section_b']['reconciliation_status']} (Unmatched: {brs_unmatched}, Variance: ₹{float(brs_var):,.2f})"

        rev_status = rep_data['section_b'].get('revenue_verification_status', 'UNVERIFIED')
        rev_text = "VERIFIED (GSTR-1 outward returns verified)" if rev_status == 'VERIFIED' else "UNVERIFIED (GSTR-1 / e-way bill evidence missing)"

        sum_data = [
            ("Metric / Dimension", "Value"),
            ("Company Name", rep_data['company_name']),
            ("CIN / PAN", f"{rep_data['section_a']['cin']} / {rep_data['section_a']['pan']}"),
            ("Engagement Scope", rep_data['section_a']['engagement_type']),
            ("Trial Balance Status", rep_data['section_b']['trial_balance_status']),
            ("Bank Reconciliation", brs_detail),
            ("Revenue Verification Status", rev_text),
            ("Revenue from Operations (₹)", float(rep_data['section_c']['revenue_from_operations'])),
            ("Total Expenses (₹)", float(rep_data['section_c']['total_expenses'])),
            ("Net Profit / Loss (₹)", float(rep_data['section_c']['net_profit_loss'])),
            ("Total Assets (₹)", float(rep_data['section_c']['total_assets'])),
            ("Overall Materiality (₹)", float(rep_data['section_b']['overall_materiality'])),
            ("Open Critical Exceptions", rep_data['section_b']['critical_unresolved_exceptions']),
            ("SA 230 Workpapers Approved", f"{rep_data['section_b']['total_workpapers'] - rep_data['section_b']['unreviewed_workpapers_count']} / {rep_data['section_b']['total_workpapers']}"),
            ("Statutory Opinion Status", "FINAL CERTIFIED (True & Fair View)" if is_final else "DRAFT (Statutory opinion cannot be issued prior to partner sign-off)"),
            ("Report Integrity Verdict", "PASS" if is_final else f"BLOCKED ({len(blockers)} unresolved condition(s))"),
        ]
        for r_idx, row in enumerate(sum_data, start=4):
            ws_sum.cell(row=r_idx, column=1, value=row[0]).border = border
            c2 = ws_sum.cell(row=r_idx, column=2, value=row[1])
            c2.border = border
            if isinstance(row[1], float):
                c2.number_format = '₹#,##0.00'
        style_header_row(ws_sum, 4, 2)
        autofit(ws_sum)

        # Financial Statements Extraction
        fs_data = rep_data['section_c'].get('fin_statements') or {}
        bs_data = fs_data.get('balance_sheet', {})
        pl_data = fs_data.get('profit_and_loss', {})

        # =========================================================================
        # TAB 3: Balance Sheet (Schedule III Division I)
        # =========================================================================
        ws_bs = wb.create_sheet(title="Balance Sheet")
        ws_bs["A1"] = f"BALANCE SHEET: {rep_data['company_name']}"
        ws_bs["A1"].font = title_font
        fy_clean = rep_data['financial_year']
        ws_bs["A2"] = f"As at 31st March, {fy_clean.split('-')[-1] if '-' in fy_clean else fy_clean} (Companies Act, 2013 Schedule III Division I)"

        bs_headers = ["Particulars", "Note No.", "Amount (₹)"]
        ws_bs.append([])
        ws_bs.append(bs_headers)
        style_header_row(ws_bs, 3, 3)

        eq_liab = bs_data.get('equity_and_liabilities', {})
        sh_funds = eq_liab.get('shareholders_funds', {})
        nc_liab = eq_liab.get('non_current_liabilities', {})
        cur_liab = eq_liab.get('current_liabilities', {})

        assets_sec = bs_data.get('assets', {})
        nc_assets = assets_sec.get('non_current_assets', {})
        cur_assets = assets_sec.get('current_assets', {})

        bs_rows = [
            ("I. EQUITY AND LIABILITIES", "", None, True, False),
            ("(1) Shareholders' Funds", "", None, True, False),
            ("  (a) Share Capital", "1", float(sh_funds.get('share_capital', 0.0) or 0.0), False, False),
            ("  (b) Reserves and Surplus (Retained Earnings less Loss)", "2", float(sh_funds.get('reserves_and_surplus', 0.0) or 0.0), False, False),
            ("Subtotal Shareholders' Funds", "", "=SUM(C6:C7)", True, True),
            ("(2) Non-Current Liabilities", "", None, True, False),
            ("  (a) Long-Term Borrowings (Term Loan)", "3", float(nc_liab.get('long_term_borrowings', 0.0) or 0.0), False, False),
            ("  (b) Deferred Tax Liabilities (Net)", "4", float(nc_liab.get('deferred_tax_liabilities', 0.0) or 0.0), False, False),
            ("  (c) Long-Term Provisions", "5", float(nc_liab.get('long_term_provisions', 0.0) or 0.0), False, False),
            ("Subtotal Non-Current Liabilities", "", "=SUM(C10:C12)", True, True),
            ("(3) Current Liabilities", "", None, True, False),
            ("  (a) Short-Term Borrowings", "6", float(cur_liab.get('short_term_borrowings', 0.0) or 0.0), False, False),
            ("  (b) Trade Payables (MSME & Others)", "7", float(cur_liab.get('trade_payables', 0.0) or 0.0), False, False),
            ("  (c) Other Current Liabilities (Output GST)", "8", float(cur_liab.get('other_current_liabilities', 0.0) or 0.0), False, False),
            ("  (d) Short-Term Provisions / Statutory Dues", "9", float(cur_liab.get('short_term_provisions', 0.0) or 0.0), False, False),
            ("Subtotal Current Liabilities", "", "=SUM(C15:C18)", True, True),
            ("TOTAL EQUITY AND LIABILITIES", "", "=C8+C13+C19", True, "TOTAL"),
            ("", "", None, False, False),
            ("II. ASSETS", "", None, True, False),
            ("(1) Non-Current Assets", "", None, True, False),
            ("  (a) Property, Plant and Equipment (Gross less Acc. Depn)", "10", float(nc_assets.get('property_plant_and_equipment', nc_assets.get('property_plant_equipment', 0.0)) or 0.0), False, False),
            ("  (b) Intangible Assets", "11", float(nc_assets.get('intangible_assets', 0.0) or 0.0), False, False),
            ("  (c) Non-Current Investments", "12", float(nc_assets.get('non_current_investments', 0.0) or 0.0), False, False),
            ("  (d) Long-Term Loans and Advances", "13", float(nc_assets.get('long_term_loans_and_advances', 0.0) or 0.0), False, False),
            ("Subtotal Non-Current Assets", "", "=SUM(C24:C27)", True, True),
            ("(2) Current Assets", "", None, True, False),
            ("  (a) Inventories", "14", float(cur_assets.get('inventories', 0.0) or 0.0), False, False),
            ("  (b) Trade Receivables", "15", float(cur_assets.get('trade_receivables', 0.0) or 0.0), False, False),
            ("  (c) Cash and Cash Equivalents (Bank & Cash)", "16", float(cur_assets.get('cash_and_cash_equivalents', 0.0) or 0.0), False, False),
            ("  (d) Short-Term Loans and Advances", "17", float(cur_assets.get('short_term_loans_and_advances', 0.0) or 0.0), False, False),
            ("  (e) Other Current Assets (GST Input Credits)", "18", float(cur_assets.get('other_current_assets', 0.0) or 0.0), False, False),
            ("Subtotal Current Assets", "", "=SUM(C30:C34)", True, True),
            ("TOTAL ASSETS", "", "=C28+C35", True, "TOTAL"),
            ("", "", None, False, False),
            ("STATUTORY EQUILIBRIUM AUDIT VERIFICATION", "", None, True, False),
            ("Balance Sheet Variance (Total Assets - Total Equity & Liabilities)", "", "=C36-C20", True, False),
            ("Double-Entry Equilibrium Status", "", '=IF(ABS(C39)<1.0,"BALANCED (Zero Discrepancy)","IMBALANCE DETECTED")', True, False)
        ]

        for idx, (particulars, note, val, is_b, is_tot) in enumerate(bs_rows, start=4):
            c1 = ws_bs.cell(row=idx, column=1, value=particulars)
            c2 = ws_bs.cell(row=idx, column=2, value=note)
            c3 = ws_bs.cell(row=idx, column=3, value=val)
            c1.border = border
            c2.border = border
            c3.border = border
            if is_b:
                c1.font = bold_font
                c2.font = bold_font
                c3.font = bold_font
            else:
                c1.font = regular_font
                c2.font = regular_font
                c3.font = regular_font
            if is_tot == "TOTAL":
                c1.border = top_thin_bottom_double
                c2.border = top_thin_bottom_double
                c3.border = top_thin_bottom_double
                c1.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                c2.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                c3.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            elif is_tot:
                c3.border = Border(top=Side(style='thin', color='CBD5E1'), bottom=Side(style='thin', color='CBD5E1'))
            if val is not None and (isinstance(val, float) or (isinstance(val, str) and val.startswith("="))) and not "IF(" in str(val):
                c3.number_format = '₹#,##0.00'
                c3.alignment = Alignment(horizontal="right")
            if idx == 40:
                c3.font = Font(name="Calibri", size=10, bold=True, color="166534")

        autofit(ws_bs)

        # =========================================================================
        # TAB 4: Statement of Profit and Loss (Schedule III Division I)
        # =========================================================================
        ws_pl = wb.create_sheet(title="Profit and Loss")
        ws_pl["A1"] = f"STATEMENT OF PROFIT AND LOSS: {rep_data['company_name']}"
        ws_pl["A1"].font = title_font
        ws_pl["A2"] = f"For the year ended 31st March, {fy_clean.split('-')[-1] if '-' in fy_clean else fy_clean} (Schedule III Division I)"

        pl_headers = ["Particulars", "Note No.", "Amount (₹)"]
        ws_pl.append([])
        ws_pl.append(pl_headers)
        style_header_row(ws_pl, 3, 3)

        exp_sec = pl_data.get('expenses', {})
        pl_rows = [
            ("I. REVENUE", "", None, True, False),
            ("  Revenue from Operations (Domestic & Export Sales)", "19", float(pl_data.get('revenue_from_operations', 0.0) or 0.0), False, False),
            ("  Other Income", "20", float(pl_data.get('other_income', 0.0) or 0.0), False, False),
            ("TOTAL REVENUE (I)", "", "=SUM(C5:C6)", True, "TOTAL"),
            ("", "", None, False, False),
            ("II. EXPENSES", "", None, True, False),
            ("  Cost of Materials Consumed (Raw Material Purchases)", "21", float(exp_sec.get('cost_of_materials_consumed', 0.0) or 0.0), False, False),
            ("  Employee Benefits Expense", "22", float(exp_sec.get('employee_benefits_expense', exp_sec.get('employee_benefits', 0.0)) or 0.0), False, False),
            ("  Finance Costs", "23", float(exp_sec.get('finance_costs', 0.0) or 0.0), False, False),
            ("  Depreciation and Amortization Expense", "24", float(exp_sec.get('depreciation_and_amortization', 0.0) or 0.0), False, False),
            ("  Other Operating & Administrative Expenses", "25", float(exp_sec.get('other_expenses', 0.0) or 0.0), False, False),
            ("TOTAL EXPENSES (II)", "", "=SUM(C10:C14)", True, "TOTAL"),
            ("", "", None, False, False),
            ("III. PROFIT / (LOSS) BEFORE TAX (I - II)", "", "=C7-C15", True, "TOTAL"),
            ("IV. TAX EXPENSE", "", None, True, False),
            ("  Current Tax", "26", float(pl_data.get('tax_expense', 0.0) or 0.0), False, False),
            ("  Deferred Tax", "27", 0.0, False, False),
            ("Total Tax Expense", "", "=SUM(C19:C20)", True, False),
            ("V. PROFIT / (LOSS) FOR THE PERIOD (III - IV)", "", "=C17-C21", True, "TOTAL")
        ]

        for idx, (particulars, note, val, is_b, is_tot) in enumerate(pl_rows, start=4):
            c1 = ws_pl.cell(row=idx, column=1, value=particulars)
            c2 = ws_pl.cell(row=idx, column=2, value=note)
            c3 = ws_pl.cell(row=idx, column=3, value=val)
            c1.border = border
            c2.border = border
            c3.border = border
            if is_b:
                c1.font = bold_font
                c2.font = bold_font
                c3.font = bold_font
            else:
                c1.font = regular_font
                c2.font = regular_font
                c3.font = regular_font
            if is_tot == "TOTAL":
                c1.border = top_thin_bottom_double
                c2.border = top_thin_bottom_double
                c3.border = top_thin_bottom_double
                c1.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                c2.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                c3.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if val is not None and (isinstance(val, float) or (isinstance(val, str) and val.startswith("="))):
                c3.number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
                c3.alignment = Alignment(horizontal="right")

        autofit(ws_pl)

        # =========================================================================
        # TAB 5: Trial Balance (Authoritative 27 General Ledger Accounts)
        # =========================================================================
        ws_tb = wb.create_sheet(title="Trial Balance")
        ws_tb["A1"] = f"TRIAL BALANCE & GENERAL LEDGER FOOTING: {rep_data['company_name']}"
        ws_tb["A1"].font = title_font
        ws_tb["A2"] = "Authoritative Chart of Accounts Snapshot (Companies Act, 2013 Double-Entry Verification)"

        tb_headers = ["Account Code", "Account Name", "Schedule III Group", "Opening Balance (₹)", "Closing Debit (₹)", "Closing Credit (₹)", "Net Balance (₹)", "Adjusted Balance (₹)"]
        ws_tb.append([])
        ws_tb.append(tb_headers)
        style_header_row(ws_tb, 3, len(tb_headers))

        tb_obj = engagement.trial_balances.first()
        snapshot_accounts = tb_obj.accounts_snapshot if tb_obj and tb_obj.accounts_snapshot else []

        if not snapshot_accounts:
            for acc in engagement.company.ledger_accounts.all().select_related('coa'):
                snapshot_accounts.append({
                    'account_code': acc.code or '-',
                    'account_name': acc.name,
                    'schedule_iii_group': acc.coa.get_schedule_iii_group_display() if acc.coa else 'UNMAPPED',
                    'opening_balance': str(acc.opening_balance),
                    'debit': str(acc.closing_balance) if acc.closing_balance_type == 'Dr' else '0.00',
                    'credit': str(acc.closing_balance) if acc.closing_balance_type == 'Cr' else '0.00',
                    'net_balance': str(acc.closing_balance),
                    'adjusted_balance': str(acc.adjusted_balance or acc.closing_balance)
                })

        start_tb_row = 4
        for acc in snapshot_accounts:
            code = acc.get('account_code') or acc.get('code') or '-'
            name = acc.get('account_name') or acc.get('name') or ''
            group = acc.get('schedule_iii_group') or 'UNMAPPED'
            op_val = float(acc.get('opening_balance', 0.0) or 0.0)
            dr_val = float(acc.get('debit', acc.get('debit_amount', 0.0)) or 0.0)
            cr_val = float(acc.get('credit', acc.get('credit_amount', 0.0)) or 0.0)
            net_val = dr_val - cr_val
            adj_val = float(acc.get('adjusted_balance', dr_val if dr_val > 0 else cr_val) or 0.0)

            ws_tb.append([code, name, group, op_val, dr_val, cr_val, net_val, adj_val])
            cur_r = ws_tb.max_row
            ws_tb.cell(row=cur_r, column=4).number_format = '₹#,##0.00'
            ws_tb.cell(row=cur_r, column=5).number_format = '₹#,##0.00'
            ws_tb.cell(row=cur_r, column=6).number_format = '₹#,##0.00'
            ws_tb.cell(row=cur_r, column=7).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            ws_tb.cell(row=cur_r, column=8).number_format = '₹#,##0.00'
            for col in range(1, 9):
                ws_tb.cell(row=cur_r, column=col).border = border
                ws_tb.cell(row=cur_r, column=col).font = regular_font

        end_tb_row = ws_tb.max_row
        tot_tb_row = end_tb_row + 1

        # Total Row with Excel Formulas!
        ws_tb.cell(row=tot_tb_row, column=1, value="-")
        ws_tb.cell(row=tot_tb_row, column=2, value="TOTAL GENERAL LEDGER / TRIAL BALANCE")
        ws_tb.cell(row=tot_tb_row, column=3, value=f"{len(snapshot_accounts)} AUTHORITATIVE ACCOUNTS")
        ws_tb.cell(row=tot_tb_row, column=4, value=f"=SUM(D{start_tb_row}:D{end_tb_row})")
        ws_tb.cell(row=tot_tb_row, column=5, value=f"=SUM(E{start_tb_row}:E{end_tb_row})")
        ws_tb.cell(row=tot_tb_row, column=6, value=f"=SUM(F{start_tb_row}:F{end_tb_row})")
        ws_tb.cell(row=tot_tb_row, column=7, value=f"=E{tot_tb_row}-F{tot_tb_row}")
        ws_tb.cell(row=tot_tb_row, column=8, value=f"=SUM(H{start_tb_row}:H{end_tb_row})")

        for col in range(1, 9):
            c = ws_tb.cell(row=tot_tb_row, column=col)
            c.font = bold_font
            c.border = top_thin_bottom_double
            c.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if col in [4, 5, 6, 7, 8]:
                c.number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
                c.alignment = Alignment(horizontal="right")

        # Footing Verdict Row
        verdict_row = tot_tb_row + 1
        ws_tb.cell(row=verdict_row, column=2, value="DOUBLE-ENTRY FOOTING EQUILIBRIUM:").font = bold_font
        ws_tb.cell(row=verdict_row, column=5, value=f'=IF(ABS(G{tot_tb_row})<0.01,"BALANCED (Total Debits == Total Credits; Diff: ₹0.00)","UNBALANCED (Imbalance Detected)")')
        ws_tb.cell(row=verdict_row, column=5).font = Font(name="Calibri", size=10, bold=True, color="166534")

        autofit(ws_tb)

        # =========================================================================
        # TAB 6: BRS & Reconciliations Suite
        # =========================================================================
        ws_brs = wb.create_sheet(title="BRS Reconciliation")
        ws_brs["A1"] = f"BANK & CROSS-DOCUMENT RECONCILIATIONS: {rep_data['company_name']}"
        ws_brs["A1"].font = title_font
        ws_brs["A2"] = "Independent Multi-Tier Reconciliations (Books vs Statements vs Subledgers vs Statutory Returns)"

        brs_headers = [
            "Reconciliation Type", "Audit Reconciliation Area",
            "Source A (Books / Control)", "Source A Balance (₹)",
            "Source B (Subledger / Statement)", "Source B Balance (₹)",
            "Calculated Variance (₹)", "Records Inspected",
            "Audit Status", "Unexplained Diff (₹)", "Root Cause & Audit Action Required"
        ]
        ws_brs.append([])
        ws_brs.append(brs_headers)
        style_header_row(ws_brs, 3, len(brs_headers))

        for r in rep_data['section_f'].get('cross_document_checks', []):
            ws_brs.append([
                r.get('recon_type', '-'),
                r.get('recon_title', '-'),
                r.get('source_a_name', 'General Ledger / Books'),
                float(r.get('source_a_balance', 0.0) or 0.0),
                r.get('source_b_name', 'Subledger / Portal Return'),
                float(r.get('source_b_balance', 0.0) or 0.0),
                float(r.get('unreconciled_variance', 0.0) or 0.0),
                r.get('total_items', r.get('matched_count', 0) + r.get('unmatched_count', 0)),
                r.get('status', '-'),
                float(r.get('unreconciled_variance', 0.0) or 0.0) if r.get('status') == 'VARIANCE_DETECTED' else 0.0,
                r.get('root_cause') or '-'
            ])
            cur_r = ws_brs.max_row
            ws_brs.cell(row=cur_r, column=4).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            ws_brs.cell(row=cur_r, column=6).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            ws_brs.cell(row=cur_r, column=7).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            ws_brs.cell(row=cur_r, column=10).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            for col in range(1, 12):
                ws_brs.cell(row=cur_r, column=col).border = border
                ws_brs.cell(row=cur_r, column=col).font = regular_font

        autofit(ws_brs)

        # =========================================================================
        # TAB 7: Detailed Account Schedules (FAR, Debtors, Creditors, MSME 43B(h))
        # =========================================================================
        ws_sch = wb.create_sheet(title="Account Schedules")
        ws_sch["A1"] = f"COMPREHENSIVE ACCOUNT & SUBLEDGER SCHEDULES: {rep_data['company_name']}"
        ws_sch["A1"].font = title_font

        # Section 1: Summary Matrix
        ws_sch.cell(row=3, column=1, value="SCHEDULE SUMMARY & RECONCILIATION MATRICES").font = bold_font
        sum_sch_headers = ["Schedule / Subledger Head", "Count", "Gross / Outstanding (₹)", "Statutory Compliance Status / Observations"]
        ws_sch.append(sum_sch_headers)
        style_header_row(ws_sch, 4, 4)

        sch_sum_rows = [
            ("Fixed Assets Register (PPE Gross Block)", rep_data['section_g'].get('fixed_assets_count', 0), float(rep_data['section_g'].get('fixed_assets_gross_block', 0)), f"Sch II Depn: ₹{float(rep_data['section_g'].get('schedule_ii_book_depreciation', 0)):,.2f} | Sec 32 Depn: ₹{float(rep_data['section_g'].get('section_32_tax_depreciation', 0)):,.2f}"),
            ("Trade Receivables (Sundry Debtors Ageing)", rep_data['section_g'].get('receivables_count', 0), float(rep_data['section_g'].get('receivables_aging_total', 0)), "Ageing schedule analyzed across 6 Schedule III time brackets"),
            ("Trade Payables (Sundry Creditors Ageing)", rep_data['section_g'].get('payables_count', 0), float(rep_data['section_g'].get('payables_aging_total', 0)), "Ageing schedule analyzed with MSME stratification"),
            ("MSMED Act Overdue Payables (>45 Days)", rep_data['section_g'].get('msme_overdue_count', 0), float(rep_data['section_g'].get('msme_overdue_section_43bh_total', 0)), "Section 43B(h) disallowance scrutiny applied; reported in Form 3CD Clause 22")
        ]
        for r_idx, row in enumerate(sch_sum_rows, start=5):
            for c_idx, val in enumerate(row, start=1):
                c = ws_sch.cell(row=r_idx, column=c_idx, value=val)
                c.border = border
                c.font = regular_font
                if isinstance(val, float):
                    c.number_format = '₹#,##0.00'

        # Section 2: Detailed Fixed Asset Register (180 Assets)
        cur_r = ws_sch.max_row + 3
        ws_sch.cell(row=cur_r, column=1, value="1. FIXED ASSET REGISTER (FAR) SCHEDULE & DUAL DEPRECIATION").font = bold_font
        cur_r += 1
        far_headers = ["Asset ID", "Asset Description", "Category", "Acquisition Date", "Useful Life (Yrs)", "Original Cost (₹)", "Schedule II Depn (₹)", "Section 32 Tax Depn (₹)", "Net Book Value (₹)"]
        for c_idx, h in enumerate(far_headers, start=1):
            ws_sch.cell(row=cur_r, column=c_idx, value=h)
        style_header_row(ws_sch, cur_r, len(far_headers), fill=sec_header_fill)

        far_start = cur_r + 1
        for fa in engagement.fixed_assets.all():
            cur_r += 1
            acq_date = fa.acquisition_date.strftime('%d-%b-%Y') if fa.acquisition_date else '-'
            cost_val = float(fa.original_cost)
            sch_ii = float(fa.sch_ii_depreciation or 0.0)
            sec_32 = float(fa.sec_32_depreciation or 0.0)
            nbv = float(fa.carrying_amount) if fa.carrying_amount is not None else max(0.0, cost_val - float(fa.accumulated_depreciation or 0.0) - sch_ii)
            ws_sch.append([fa.asset_id, fa.asset_name, fa.category, acq_date, fa.useful_life_years or 10, cost_val, sch_ii, sec_32, nbv])
            r_idx = ws_sch.max_row
            ws_sch.cell(row=r_idx, column=6).number_format = '₹#,##0.00'
            ws_sch.cell(row=r_idx, column=7).number_format = '₹#,##0.00'
            ws_sch.cell(row=r_idx, column=8).number_format = '₹#,##0.00'
            ws_sch.cell(row=r_idx, column=9).number_format = '₹#,##0.00'
            for c_i in range(1, 10):
                ws_sch.cell(row=r_idx, column=c_i).border = border
                ws_sch.cell(row=r_idx, column=c_i).font = regular_font

        far_end = ws_sch.max_row
        cur_r = far_end + 1
        ws_sch.cell(row=cur_r, column=1, value="-")
        ws_sch.cell(row=cur_r, column=2, value="TOTAL FIXED ASSET REGISTER (FAR)")
        ws_sch.cell(row=cur_r, column=3, value=f"{engagement.fixed_assets.count()} ASSETS")
        ws_sch.cell(row=cur_r, column=6, value=f"=SUM(F{far_start}:F{far_end})")
        ws_sch.cell(row=cur_r, column=7, value=f"=SUM(G{far_start}:G{far_end})")
        ws_sch.cell(row=cur_r, column=8, value=f"=SUM(H{far_start}:H{far_end})")
        ws_sch.cell(row=cur_r, column=9, value=f"=SUM(I{far_start}:I{far_end})")
        for col in range(1, 10):
            c = ws_sch.cell(row=cur_r, column=col)
            c.font = bold_font
            c.border = top_thin_bottom_double
            c.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if col in [6, 7, 8, 9]:
                c.number_format = '₹#,##0.00'

        # Section 3: Detailed Sundry Debtors Ageing Schedule (190 Debtors)
        cur_r += 3
        ws_sch.cell(row=cur_r, column=1, value="2. SUNDRY DEBTORS (TRADE RECEIVABLES) AGEING SCHEDULE").font = bold_font
        cur_r += 1
        debtor_headers = ["Party Name", "PAN", "GSTIN", "Total Outstanding (₹)", "< 30 Days (₹)", "31-60 Days (₹)", "61-90 Days (₹)", "91-180 Days (₹)", "181-365 Days (₹)", "> 365 Days (₹)"]
        for c_idx, h in enumerate(debtor_headers, start=1):
            ws_sch.cell(row=cur_r, column=c_idx, value=h)
        style_header_row(ws_sch, cur_r, len(debtor_headers), fill=sec_header_fill)

        debtor_start = cur_r + 1
        for d in engagement.aging_items.filter(item_type='RECEIVABLE'):
            tot_amt = float(d.outstanding_amount)
            b_30 = tot_amt if d.ageing_days <= 30 else 0.0
            b_60 = tot_amt if 30 < d.ageing_days <= 60 else 0.0
            b_90 = tot_amt if 60 < d.ageing_days <= 90 else 0.0
            b_180 = tot_amt if 90 < d.ageing_days <= 180 else 0.0
            b_365 = tot_amt if 180 < d.ageing_days <= 365 else 0.0
            b_gt365 = tot_amt if d.ageing_days > 365 else 0.0

            ws_sch.append([d.party_name, d.party_pan or '-', d.party_gstin or '-', tot_amt, b_30, b_60, b_90, b_180, b_365, b_gt365])
            r_idx = ws_sch.max_row
            for c_i in range(4, 11):
                ws_sch.cell(row=r_idx, column=c_i).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            for c_i in range(1, 11):
                ws_sch.cell(row=r_idx, column=c_i).border = border
                ws_sch.cell(row=r_idx, column=c_i).font = regular_font

        debtor_end = ws_sch.max_row
        cur_r = debtor_end + 1
        ws_sch.cell(row=cur_r, column=1, value="TOTAL TRADE RECEIVABLES (DEBTORS)")
        ws_sch.cell(row=cur_r, column=4, value=f"=SUM(D{debtor_start}:D{debtor_end})")
        ws_sch.cell(row=cur_r, column=5, value=f"=SUM(E{debtor_start}:E{debtor_end})")
        ws_sch.cell(row=cur_r, column=6, value=f"=SUM(F{debtor_start}:F{debtor_end})")
        ws_sch.cell(row=cur_r, column=7, value=f"=SUM(G{debtor_start}:G{debtor_end})")
        ws_sch.cell(row=cur_r, column=8, value=f"=SUM(H{debtor_start}:H{debtor_end})")
        ws_sch.cell(row=cur_r, column=9, value=f"=SUM(I{debtor_start}:I{debtor_end})")
        ws_sch.cell(row=cur_r, column=10, value=f"=SUM(J{debtor_start}:J{debtor_end})")
        for col in range(1, 11):
            c = ws_sch.cell(row=cur_r, column=col)
            c.font = bold_font
            c.border = top_thin_bottom_double
            c.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if col >= 4:
                c.number_format = '₹#,##0.00'

        # Section 4: Detailed Sundry Creditors & MSME Schedule (130 Vendors)
        cur_r += 3
        ws_sch.cell(row=cur_r, column=1, value="3. SUNDRY CREDITORS (TRADE PAYABLES) & MSME AGEING SCHEDULE").font = bold_font
        cur_r += 1
        creditor_headers = ["Supplier Name", "MSME Category", "PAN", "Total Outstanding (₹)", "< 30 Days (₹)", "31-60 Days (₹)", "> 45 Days Overdue (₹)", "Section 43B(h) Status"]
        for c_idx, h in enumerate(creditor_headers, start=1):
            ws_sch.cell(row=cur_r, column=c_idx, value=h)
        style_header_row(ws_sch, cur_r, len(creditor_headers), fill=sec_header_fill)

        creditor_start = cur_r + 1
        for c_item in engagement.aging_items.filter(item_type='PAYABLE'):
            tot_amt = float(c_item.outstanding_amount)
            b_30 = tot_amt if c_item.ageing_days <= 30 else 0.0
            b_60 = tot_amt if 30 < c_item.ageing_days <= 60 else 0.0
            b_overdue = tot_amt if (c_item.is_msme and c_item.is_overdue_43bh) else 0.0
            status_43bh = "DISALLOWANCE CANDIDATE (REVIEW)" if c_item.is_overdue_43bh else "NOT FLAGGED — REVIEW REQUIRED"

            ws_sch.append([c_item.party_name, c_item.msme_type or ('MSME' if c_item.is_msme else 'NON-MSME'), c_item.party_pan or '-', tot_amt, b_30, b_60, b_overdue, status_43bh])
            r_idx = ws_sch.max_row
            for c_i in range(4, 8):
                ws_sch.cell(row=r_idx, column=c_i).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
            for c_i in range(1, 9):
                ws_sch.cell(row=r_idx, column=c_i).border = border
                ws_sch.cell(row=r_idx, column=c_i).font = regular_font

        creditor_end = ws_sch.max_row
        cur_r = creditor_end + 1
        ws_sch.cell(row=cur_r, column=1, value="TOTAL TRADE PAYABLES (CREDITORS)")
        ws_sch.cell(row=cur_r, column=4, value=f"=SUM(D{creditor_start}:D{creditor_end})")
        ws_sch.cell(row=cur_r, column=5, value=f"=SUM(E{creditor_start}:E{creditor_end})")
        ws_sch.cell(row=cur_r, column=6, value=f"=SUM(F{creditor_start}:F{creditor_end})")
        ws_sch.cell(row=cur_r, column=7, value=f"=SUM(G{creditor_start}:G{creditor_end})")
        for col in range(1, 9):
            c = ws_sch.cell(row=cur_r, column=col)
            c.font = bold_font
            c.border = top_thin_bottom_double
            c.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if col in [4, 5, 6, 7]:
                c.number_format = '₹#,##0.00'

        # Section 5: Section 43B(h) MSME Disallowance Detailed Schedule (28 Overdue Vendors)
        cur_r += 3
        ws_sch.cell(row=cur_r, column=1, value="4. SECTION 43B(h) MSME DISALLOWANCE SCHEDULE (OVERDUE > 45 DAYS)").font = bold_font
        cur_r += 1
        msme_headers = ["Supplier Name", "MSME Type", "Invoice / Ref No.", "Overdue Days", "Total Outstanding (₹)", "Disallowance under Section 43B(h) (₹)", "Form 3CD Clause 22 Reporting"]
        for c_idx, h in enumerate(msme_headers, start=1):
            ws_sch.cell(row=cur_r, column=c_idx, value=h)
        style_header_row(ws_sch, cur_r, len(msme_headers), fill=sec_header_fill)

        msme_start = cur_r + 1
        for m in engagement.aging_items.filter(item_type='PAYABLE', is_overdue_43bh=True):
            tot_amt = float(m.outstanding_amount)
            ws_sch.append([m.party_name, m.msme_type or 'MICRO / SMALL', m.invoice_number or f"VOUCH-{m.id}", m.overdue_days_msme or 45, tot_amt, tot_amt, "To be added back to Taxable Income"])
            r_idx = ws_sch.max_row
            ws_sch.cell(row=r_idx, column=5).number_format = '₹#,##0.00'
            ws_sch.cell(row=r_idx, column=6).number_format = '₹#,##0.00'
            for c_i in range(1, 8):
                ws_sch.cell(row=r_idx, column=c_i).border = border
                ws_sch.cell(row=r_idx, column=c_i).font = regular_font

        msme_end = ws_sch.max_row
        cur_r = msme_end + 1
        ws_sch.cell(row=cur_r, column=1, value="TOTAL SECTION 43B(h) TAX DISALLOWANCE")
        ws_sch.cell(row=cur_r, column=5, value=f"=SUM(E{msme_start}:E{msme_end})")
        ws_sch.cell(row=cur_r, column=6, value=f"=SUM(F{msme_start}:F{msme_end})")
        for col in range(1, 8):
            c = ws_sch.cell(row=cur_r, column=col)
            c.font = bold_font
            c.border = top_thin_bottom_double
            c.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            if col in [5, 6]:
                c.number_format = '₹#,##0.00'

        autofit(ws_sch)

        # =========================================================================
        # TAB 8: Statutory Compliance (CARO 2020 & Form 3CD)
        # =========================================================================
        ws_stat = wb.create_sheet(title="Statutory Compliance")
        ws_stat["A1"] = "INDIA STATUTORY COMPLIANCE MATRIX (CARO 2020 & FORM 3CD)"
        ws_stat["A1"].font = title_font
        stat_data = [
            ("Statutory Check / Requirement", "Status / Finding"),
            ("Schedule III Framework Division", rep_data['section_h'].get('schedule_iii_framework', 'DIVISION_I')),
            ("Tax Audit Form Applicability", rep_data['section_h'].get('tax_audit_form', '3CA')),
            ("CARO 2020 Applicability", "Applicable" if rep_data['section_h'].get('caro_applicable', True) else "Exempt"),
            ("CARO Clauses Screened", rep_data['section_h'].get('caro_clauses_count', 0)),
            ("Form 3CD Clauses Screened", rep_data['section_h'].get('form_3cd_clauses_count', 0)),
            ("Section 43B(h) MSMED Compliance", rep_data['section_h'].get('section_43bh_msme_compliance', 'SATISFACTORY')),
            ("Section 40A(3) Cash Payment Compliance", rep_data['section_h'].get('section_40a3_cash_payments', 'CLEARED'))
        ]
        for r_idx, row in enumerate(stat_data, start=4):
            ws_stat.cell(row=r_idx, column=1, value=row[0]).border = border
            ws_stat.cell(row=r_idx, column=2, value=str(row[1])).border = border
        style_header_row(ws_stat, 4, 2)
        autofit(ws_stat)

        # =========================================================================
        # TAB 9: Audit Exceptions Risk Register
        # =========================================================================
        ws_exc = wb.create_sheet(title="Audit Exceptions")
        ws_exc["A1"] = "AUDIT EXCEPTIONS & RISK REGISTER"
        ws_exc["A1"].font = title_font
        exc_headers = ["Exception ID", "Severity", "Rule Code", "Category", "Amount Involved (₹)", "Status", "Observation", "Source Reference"]
        ws_exc.append([])
        ws_exc.append(exc_headers)
        style_header_row(ws_exc, 3, len(exc_headers))
        for exc in rep_data['section_j']['exceptions']:
            row_vals = [
                exc['exception_id'],
                exc['severity'],
                exc['rule_code'],
                exc['category'],
                float(exc['amount_involved']),
                exc['status'],
                exc['title'],
                exc['source_reference'] or '-'
            ]
            ws_exc.append(row_vals)
            cur_r = ws_exc.max_row
            ws_exc.cell(row=cur_r, column=5).number_format = '₹#,##0.00'
            for col in range(1, 9):
                ws_exc.cell(row=cur_r, column=col).border = border
        autofit(ws_exc)

        # =========================================================================
        # TAB 10: Workpapers Index (SA 230)
        # =========================================================================
        ws_wp = wb.create_sheet(title="Workpapers Index")
        ws_wp["A1"] = "WORKING PAPERS INDEX & AUDIT SIGN-OFF"
        ws_wp["A1"].font = title_font
        wp_headers = ["WP Reference", "Audit Area", "Title", "Preparer", "Reviewer", "Status", "Conclusion"]
        ws_wp.append([])
        ws_wp.append(wp_headers)
        style_header_row(ws_wp, 3, len(wp_headers))
        for wp in rep_data['section_k']['workpapers']:
            row_vals = [
                wp['wp_reference'],
                wp['audit_area'],
                wp['title'],
                wp['preparer'],
                wp['reviewer'],
                wp['status'],
                wp['proposed_conclusion']
            ]
            ws_wp.append(row_vals)
            cur_r = ws_wp.max_row
            for col in range(1, 8):
                ws_wp.cell(row=cur_r, column=col).border = border
        autofit(ws_wp)

        # =========================================================================
        # TAB 11: Audit Opinion & Governance
        # =========================================================================
        ws_op = wb.create_sheet(title="Audit Opinion & Governance")
        ws_op["A1"] = "STATUTORY AUDITOR OPINION & ENGAGEMENT GOVERNANCE"
        ws_op["A1"].font = title_font
        ws_op["A2"] = f"Standards on Auditing (SA 700 / SA 705) & Companies Act 2013 | FY: {rep_data['financial_year']}"

        op_status_label = "FINAL STATUTORY AUDIT OPINION (True and Fair View)" if is_final else "DRAFT WORKPAPER — NO STATUTORY OPINION EXPRESSED"
        ws_op["A4"] = "Statutory Opinion Verdict:"
        ws_op["A4"].font = Font(name="Calibri", size=11, bold=True)
        ws_op["B4"] = op_status_label
        ws_op["B4"].font = Font(name="Calibri", size=11, bold=True, color="166534" if is_final else "B91C1C")

        ws_op.cell(row=6, column=1, value="Statutory Auditor Mandated Disclaimer:").font = Font(name="Calibri", size=11, bold=True)
        ws_op.cell(row=7, column=1, value=rep_data['section_n']['statutory_auditor_disclaimer'])

        ws_op.cell(row=9, column=1, value="STATUTORY AUDIT INTEGRITY GATE VERIFICATIONS:").font = Font(name="Calibri", size=11, bold=True)
        gate_headers = ["Gate Check / Statutory Control", "Gate Status", "Audit Finding & Verification Evidence"]
        ws_op.cell(row=10, column=1, value=gate_headers[0])
        ws_op.cell(row=10, column=2, value=gate_headers[1])
        ws_op.cell(row=10, column=3, value=gate_headers[2])
        style_header_row(ws_op, 10, 3)

        gate_items = [
            ("Double-Entry Equilibrium & TB Footing", "PASSED" if rep_data['section_b']['trial_balance_balanced'] else "FAILED", f"Trial Balance Difference: ₹{rep_data['section_b']['trial_balance_difference']}"),
            ("Bank Reconciliation Statement", "PASSED" if (brs_unmatched == 0 and float(brs_var) == 0.0) else "REVIEW REQUIRED", brs_detail),
            ("Substantive Revenue Evidence (GSTR-1)", "PASSED" if rev_status == 'VERIFIED' else "EVIDENCE MISSING", rev_text),
            ("Exceptions Risk Register Resolution", "PASSED" if rep_data['section_b']['critical_unresolved_exceptions'] == 0 else "FAILED", f"{rep_data['section_b']['critical_unresolved_exceptions']} Critical / {rep_data['section_b']['high_unresolved_exceptions']} High Exceptions"),
            ("SA 230 Working Papers Partner Review", "PASSED" if rep_data['section_b']['unreviewed_workpapers_count'] == 0 else "PENDING", f"{rep_data['section_b']['total_workpapers'] - rep_data['section_b']['unreviewed_workpapers_count']} of {rep_data['section_b']['total_workpapers']} Workpapers Approved"),
            ("CA Partner Credential & UDIN Issuance", "VERIFIED" if is_final else "PENDING", "Official UDIN to be generated on udin.icai.org upon partner sign-off" if not is_final else "Authorized Partner Verified with ICAI UDIN"),
        ]
        for r_offset, (g_name, g_stat, g_det) in enumerate(gate_items, start=11):
            c1 = ws_op.cell(row=r_offset, column=1, value=g_name)
            c1.border = border
            c2 = ws_op.cell(row=r_offset, column=2, value=g_stat)
            c2.border = border
            c2.font = Font(name="Calibri", size=10, bold=True, color="166534" if g_stat in ["PASSED", "VERIFIED"] else "B91C1C")
            c3 = ws_op.cell(row=r_offset, column=3, value=g_det)
            c3.border = border
        autofit(ws_op)

        # =========================================================================
        # TAB 12: Cash Flow Statement (Ind AS 7 / AS-3)
        # =========================================================================
        cf = rep_data['section_c'].get('cash_flow_statement') or {}
        ws_cf = wb.create_sheet(title="Cash Flow Statement")
        ws_cf["A1"] = "CASH FLOW STATEMENT & RECONCILIATION"
        ws_cf["A1"].font = title_font
        ws_cf["A2"] = f"{cf.get('standard', 'Ind AS 7 / AS-3')} | Basis: {cf.get('computation_basis', 'DERIVED')}"
        ws_cf.append([])
        ws_cf.append(["Cash Flow Component", "Amount (₹)"])
        style_header_row(ws_cf, 4, 2)
        cf_rows = [
            ("Net Cash Flow from Operating Activities", float(cf.get('operating_cash_flow', 0.0))),
            ("Net Cash Flow from Investing Activities", float(cf.get('investing_cash_flow', 0.0))),
            ("Net Cash Flow from Financing Activities", float(cf.get('financing_cash_flow', 0.0))),
            ("Net Increase / (Decrease) in Cash", float(cf.get('net_change_in_cash', 0.0))),
            ("Opening Cash & Cash Equivalents", float(cf.get('opening_cash_and_equivalents', 0.0))),
            ("Derived Closing Cash & Cash Equivalents", float(cf.get('derived_closing_cash', 0.0))),
            ("Balance Sheet Closing Cash & Bank", float(cf.get('balance_sheet_closing_cash', 0.0))),
            ("Cash Reconciliation Variance", float(cf.get('cash_reconciliation_variance', 0.0))),
        ]
        for label, amt in cf_rows:
            ws_cf.append([label, amt])
            r_idx = ws_cf.max_row
            ws_cf.cell(row=r_idx, column=1).border = border
            ws_cf.cell(row=r_idx, column=2).border = border
            ws_cf.cell(row=r_idx, column=2).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
        autofit(ws_cf)

        # =========================================================================
        # TAB 13: Adjusted Trial Balance (Unadjusted -> AJE -> Audited)
        # =========================================================================
        adj_tb = rep_data['section_e'].get('adjusted_trial_balance') or {}
        ws_adj = wb.create_sheet(title="Adjusted Trial Balance")
        ws_adj["A1"] = "ADJUSTED TRIAL BALANCE (UNADJUSTED VS AJE VS AUDITED)"
        ws_adj["A1"].font = title_font
        adj_headers = [
            "Code", "Account Name", "Schedule III Group",
            "Unadj Debit (₹)", "Unadj Credit (₹)",
            "AJE Debit (₹)", "AJE Credit (₹)",
            "Audited Debit (₹)", "Audited Credit (₹)",
        ]
        ws_adj.append([])
        ws_adj.append(adj_headers)
        style_header_row(ws_adj, 3, len(adj_headers))
        for row in adj_tb.get('rows', []):
            ws_adj.append([
                row.get('account_code', ''),
                row.get('account_name', ''),
                row.get('schedule_iii_group', ''),
                float(row.get('unadjusted_debit', 0.0)),
                float(row.get('unadjusted_credit', 0.0)),
                float(row.get('aje_debit', 0.0)),
                float(row.get('aje_credit', 0.0)),
                float(row.get('adjusted_debit', 0.0)),
                float(row.get('adjusted_credit', 0.0)),
            ])
            r_idx = ws_adj.max_row
            for col in range(1, 10):
                cell = ws_adj.cell(row=r_idx, column=col)
                cell.border = border
                if col >= 4:
                    cell.number_format = '₹#,##0.00'
        autofit(ws_adj)

        # =========================================================================
        # TAB 14: Income Tax Computation & Notes Disclosures
        # =========================================================================
        tax_comp = rep_data['section_h'].get('tax_computation') or {}
        ws_tax = wb.create_sheet(title="Tax & Notes Disclosures")
        ws_tax["A1"] = "INCOME TAX COMPUTATION (SEC 115BAA) & DEFERRED TAX"
        ws_tax["A1"].font = title_font
        ws_tax["A2"] = str(tax_comp.get('regime', 'Income Tax Act 1961'))
        ws_tax.append([])
        ws_tax.append(["Tax Computation Line Item", "Amount (₹)"])
        style_header_row(ws_tax, 4, 2)
        tax_rows = [
            ("Audited Profit Before Tax (PBT)", float(tax_comp.get('audited_profit_before_tax', 0.0))),
            ("Add: Book Depreciation Disallowed (Sch II)", float(tax_comp.get('add_book_depreciation_disallowed', 0.0))),
            ("Add: Section 40A(3) Cash Payments > ₹10,000", float(tax_comp.get('add_sec_40a3_cash_disallowance', 0.0))),
            ("Add: Section 43B(h) Overdue MSME Payables", float(tax_comp.get('add_sec_43bh_msme_overdue_disallowance', 0.0))),
            ("Add: Section 36(1)(va) Late PF/ESI Deposits", float(tax_comp.get('add_sec_36_1_va_pf_esi_late_deposit', 0.0))),
            ("Add: Section 40(a)(ia) 30% TDS Disallowance", float(tax_comp.get('add_sec_40a_ia_30pct_tds_disallowance', 0.0))),
            ("Less: Income Tax Section 32 Depreciation", float(tax_comp.get('less_sec_32_it_depreciation', 0.0))),
            ("Computed Net Taxable Income", float(tax_comp.get('computed_net_taxable_income', 0.0))),
            ("Estimated Current Tax Liability (@ 25.168%)", float(tax_comp.get('estimated_current_tax_liability', 0.0))),
            ("Book Tax Provision Recorded", float(tax_comp.get('book_tax_provision_recorded', 0.0))),
            (f"Deferred Tax ({(tax_comp.get('deferred_tax') or {}).get('type', 'DTA/DTL')})", float((tax_comp.get('deferred_tax') or {}).get('amount', 0.0))),
        ]
        for label, amt in tax_rows:
            ws_tax.append([label, amt])
            r_idx = ws_tax.max_row
            ws_tax.cell(row=r_idx, column=1).border = border
            ws_tax.cell(row=r_idx, column=2).border = border
            ws_tax.cell(row=r_idx, column=2).number_format = '₹#,##0.00;₹-#,##0.00;₹0.00'
        autofit(ws_tax)

        buffer = io.BytesIO()
        wb.save(buffer)
        excel_bytes = buffer.getvalue()
        buffer.close()
        return excel_bytes

    @classmethod
    def export_consolidated_csv(cls, engagement) -> str:
        """Exports high-level financial summary, accounts, and exceptions as a standardized CSV"""
        if not isinstance(engagement, Engagement):
            engagement = Engagement.objects.get(id=engagement)
        rep_data = ConsolidatedAuditReportBuilder.build_report(engagement)
        output = io.StringIO()
        writer = csv.writer(output)

        from .integrity_gate import ReportIntegrityGateService
        gate_res = ReportIntegrityGateService.evaluate_integrity(engagement)
        can_sign = gate_res.get('is_ready_for_final_issue', False)
        is_final = bool(engagement.is_finalized and can_sign)
        blockers = gate_res.get('blockers', [])

        # Header info
        writer.writerow(["CAPTRIX AI - CONSOLIDATED AUDIT REPORT SUMMARY"])
        writer.writerow(["Company Name", rep_data['company_name']])
        writer.writerow(["Financial Year", rep_data['financial_year']])
        writer.writerow(["Generated At", rep_data['generated_at']])
        writer.writerow(["Engagement Status", "FINAL CERTIFIED (CA SIGNED)" if is_final else "DRAFT / UNFINALIZED — AUDIT REVIEW REQUIRED"])
        writer.writerow(["Audit Opinion Readiness", "FINAL STATUTORY OPINION (True and Fair View)" if is_final else "DRAFT - PENDING INDEPENDENT REVIEW"])
        writer.writerow(["Report Integrity Gate Verdict", "PASS (CLEAN TO SIGN)" if is_final else f"BLOCKED ({len(blockers)} integrity blockers)"])
        if blockers and not is_final:
            writer.writerow(["Active Integrity Blockers", "; ".join(blockers[:3])])
        writer.writerow([])

        # Financial Metrics
        writer.writerow(["FINANCIAL OVERVIEW"])
        writer.writerow(["Metric", "Amount (INR)", "Status / Notes"])
        writer.writerow(["Revenue from Operations", rep_data['section_c']['revenue_from_operations'], "Operating Turnover"])
        writer.writerow(["Total Expenses", rep_data['section_c']['total_expenses'], "Operating & Admin Expenses"])
        writer.writerow(["Net Profit / Loss", rep_data['section_c']['net_profit_loss'], "Profit / (Loss) for the period"])
        writer.writerow(["Total Assets", rep_data['section_c']['total_assets'], "Non-Current + Current Assets"])
        writer.writerow(["Shareholders' Funds (Equity)", rep_data['section_c'].get('total_equity', '0.00'), "Capital & Reserves"])
        writer.writerow(["Total Liabilities", rep_data['section_c']['total_liabilities'], "Non-Current + Current Liabilities"])
        writer.writerow(["Total Equity & Liabilities", rep_data['section_c'].get('total_equity_and_liabilities', '0.00'), "Shareholders' Funds + Liabilities"])
        writer.writerow(["Balance Sheet Difference", rep_data['section_c'].get('balance_sheet_difference', '0.00'), rep_data['section_c'].get('balance_sheet_status', 'BALANCED')])
        writer.writerow(["Trial Balance Difference", rep_data['section_e']['trial_balance_difference'], rep_data['section_b'].get('trial_balance_status', 'BALANCED')])
        writer.writerow(["Bank Reconciliation Status", "", rep_data['section_b'].get('reconciliation_status', 'NOT_PERFORMED')])
        rev_ev_gate = gate_res.get('gate_statuses', {}).get('procedure_evidence_gate', {}).get('revenue_cutoff_gstr1_eway', {})
        has_rev_ev_csv = bool(rev_ev_gate.get('has_evidence', False))
        rev_status = (
            "VERIFIED (GSTR-1 / Sales Register & E-Way Bill verified)"
            if has_rev_ev_csv
            else "NOT VERIFIED (uploaded return status and auditor evidence sign-off unavailable)"
        )
        writer.writerow(["Revenue Verification Status", "", rev_status])
        writer.writerow([])

        # Exceptions (deduplicated by rule and observation)
        writer.writerow(["KEY AUDIT EXCEPTIONS"])
        writer.writerow(["ID", "Severity", "Rule Code", "Category", "Amount Involved (INR)", "Status", "Observation"])
        seen_exc_keys = set()
        for exc in rep_data['section_j']['exceptions']:
            exc_key = (exc['rule_code'], str(exc['amount_involved']), exc['title'])
            if exc_key in seen_exc_keys:
                continue
            seen_exc_keys.add(exc_key)
            writer.writerow([
                exc['exception_id'],
                exc['severity'],
                exc['rule_code'],
                exc['category'],
                exc['amount_involved'],
                exc['status'],
                exc['title']
            ])
        writer.writerow([])

        # Workpapers
        writer.writerow(["WORKPAPERS INDEX"])
        writer.writerow(["Reference", "Audit Area", "Title", "Preparer", "Reviewer", "Status"])
        for wp in rep_data['section_k']['workpapers']:
            writer.writerow([
                wp['wp_reference'],
                wp['audit_area'],
                wp['title'],
                wp['preparer'],
                wp['reviewer'],
                wp['status']
            ])

        return output.getvalue()
