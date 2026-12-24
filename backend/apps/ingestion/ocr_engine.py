import os
import re
import logging
from decimal import Decimal
from PIL import Image
import numpy as np

logger = logging.getLogger(__name__)

_ocr_instance = None

def get_ocr_engine():
    """Lazily initializes and returns the singleton RapidOCR engine."""
    global _ocr_instance
    if _ocr_instance is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ocr_instance = RapidOCR()
            logger.info("RapidOCR original offline OCR engine initialized successfully.")
        except Exception as e:
            logger.error(f"Failed to initialize RapidOCR engine: {e}")
            _ocr_instance = None
    return _ocr_instance


class OriginalOCREngine:
    """
    100% Offline, Deterministic, Original Optical Character Recognition (OCR) Engine.
    Uses RapidOCR (ONNX Runtime + OpenCV) to process:
    1. Scanned audit vouchers, cheques, invoices, and payment receipts (PNG, JPG, TIFF).
    2. Scanned / image-only bank statements and passbook PDFs.
    Zero external cloud AI dependencies. Full client confidentiality.
    """

    @staticmethod
    def process_image(img_input) -> list[dict]:
        """
        Runs OCR on an image file path or PIL Image object.
        Returns a list of detected items: [{'box': [[x1,y1],...], 'text': str, 'confidence': float, 'center_y': float, 'center_x': float}]
        """
        engine = get_ocr_engine()
        if not engine:
            return []

        try:
            if isinstance(img_input, str):
                results, _ = engine(img_input)
            elif isinstance(img_input, Image.Image):
                img_np = np.array(img_input.convert('RGB'))
                results, _ = engine(img_np)
            else:
                results, _ = engine(img_input)

            if not results:
                return []

            parsed_items = []
            for item in results:
                box, text, score = item[0], item[1], float(item[2])
                # Calculate center coordinates for coordinate clustering
                xs = [pt[0] for pt in box]
                ys = [pt[1] for pt in box]
                center_x = sum(xs) / len(xs)
                center_y = sum(ys) / len(ys)
                min_x = min(xs)
                max_x = max(xs)

                parsed_items.append({
                    'box': box,
                    'text': str(text).strip(),
                    'confidence': score,
                    'center_x': center_x,
                    'center_y': center_y,
                    'min_x': min_x,
                    'max_x': max_x,
                })

            return parsed_items
        except Exception as e:
            logger.exception(f"Error during OCR extraction: {e}")
            return []

    @staticmethod
    def structure_ocr_lines(ocr_items: list[dict], y_tolerance: float = 12.0) -> list[dict]:
        """
        Clusters OCR text tokens into horizontal lines based on Y-coordinates,
        then sorts tokens left-to-right within each line.
        """
        if not ocr_items:
            return []

        # Sort all tokens by top-to-bottom Y center
        sorted_by_y = sorted(ocr_items, key=lambda it: it['center_y'])

        lines = []
        curr_line = [sorted_by_y[0]]
        curr_y = sorted_by_y[0]['center_y']

        for it in sorted_by_y[1:]:
            if abs(it['center_y'] - curr_y) <= y_tolerance:
                curr_line.append(it)
                # Update running average Y
                curr_y = sum(x['center_y'] for x in curr_line) / len(curr_line)
            else:
                lines.append(curr_line)
                curr_line = [it]
                curr_y = it['center_y']

        if curr_line:
            lines.append(curr_line)

        # Sort each line left-to-right by min_x
        structured_lines = []
        for line in lines:
            line_sorted = sorted(line, key=lambda it: it['min_x'])
            full_text = " ".join(t['text'] for t in line_sorted)
            structured_lines.append({
                'tokens': line_sorted,
                'text': full_text,
                'avg_y': sum(t['center_y'] for t in line_sorted) / len(line_sorted),
                'min_x': line_sorted[0]['min_x'],
                'max_x': line_sorted[-1]['max_x']
            })

        return structured_lines

    @staticmethod
    def extract_metadata_from_lines(structured_lines: list[dict]) -> dict:
        """Extracts CIN, PAN, GSTIN, FY, and entity header from scanned OCR lines."""
        meta: dict = {}
        full_text = "\n".join(line.get('text', '') for line in structured_lines[:20])
        cin_m = re.search(r'\b([UL]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b', full_text)
        if cin_m:
            meta['cin'] = cin_m.group(1)
        gst_m = re.search(r'\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b', full_text)
        if gst_m:
            meta['gstin'] = gst_m.group(1)
        pan_m = re.search(r'\b([A-Z]{5}\d{4}[A-Z])\b', full_text)
        if pan_m:
            meta['pan'] = pan_m.group(1)
        fy_m = re.search(r'\b(FY\s*\d{4}[-–]\d{2,4})\b', full_text, re.IGNORECASE)
        if fy_m:
            meta['financial_year'] = fy_m.group(1)
        for line in structured_lines[:8]:
            t = line.get('text', '').strip()
            if any(sfx in t.lower() for sfx in ['private limited', 'pvt ltd', 'pvt. ltd', 'limited', 'llp']):
                if len(t) <= 120:
                    meta['company_name'] = t
                    break
        return meta

    _HEADER_PHRASE_RX = re.compile(
        r'('
        r'txn\s*date|value\s*date|posting\s*date|due\s*date|payment\s*date|'
        r'account\s*code|account\s*name|account\s*no|ledger\s*name|party\s*name|'
        r'chq\s*/?\s*ref\s*no|cheque\s*no|utr\s*no|voucher\s*no|invoice\s*no|'
        r'closing\s*debit|closing\s*credit|opening\s*debit|opening\s*credit|'
        r'taxable\s*value|particulars|description|narration|withdrawal|deposit|'
        r'debit\s*\(?inr\)?|credit\s*\(?inr\)?|debit|credit|balance|amount|dr|cr|date'
        r')',
        re.IGNORECASE,
    )

    @classmethod
    def _split_wide_token(cls, tok: dict, header_mode: bool = False) -> list[dict]:
        """Split a wide OCR bounding box into sub-tokens preserving proportional X-coordinates."""
        text = tok.get('text', '')
        if not text:
            return []
        total_len = max(1, len(text))
        min_x = float(tok.get('min_x', 0.0))
        max_x = float(tok.get('max_x', min_x + total_len))
        width = max(1.0, max_x - min_x)

        # 1. Split on 2+ spaces first
        multi_space_parts = [(m.group(0), m.start(), m.end()) for m in re.finditer(r'\S+(?: \S+)*', text)]
        if len(multi_space_parts) == 1 and '  ' in text:
            multi_space_parts = [(m.group(0), m.start(), m.end()) for m in re.finditer(r'\S+', text)]

        # 2. On header lines, split known multi-word column names even when single-spaced
        spans: list[tuple[str, int, int]] = []
        if header_mode and len(multi_space_parts) <= 2:
            matches = list(cls._HEADER_PHRASE_RX.finditer(text))
            if len(matches) >= 2:
                for m in matches:
                    spans.append((m.group(0).strip(), m.start(), m.end()))
        if not spans:
            spans = multi_space_parts

        if len(spans) <= 1:
            return [tok]

        out = []
        for sub_text, s_idx, e_idx in spans:
            sub_clean = sub_text.strip()
            if not sub_clean:
                continue
            s_min = min_x + (s_idx / total_len) * width
            s_max = min_x + (e_idx / total_len) * width
            out.append({
                'box': tok.get('box', []),
                'text': sub_clean,
                'confidence': tok.get('confidence', 1.0),
                'min_x': s_min,
                'max_x': s_max,
                'center_x': (s_min + s_max) / 2.0,
                'center_y': tok.get('center_y', 0.0),
            })
        return out or [tok]

    @staticmethod
    def extract_financial_rows_from_lines(structured_lines: list[dict], original_filename: str = '') -> tuple[list[str], list[dict], str]:
        """Extracts header-aligned financial tabular rows from structured OCR lines."""
        from .parsers import (
            parse_indian_amount,
            normalize_financial_header_name,
            classify_document_by_name_and_headers,
        )

        default_headers = ['Date', 'Particulars', 'Chq / Ref No', 'Debit', 'Credit', 'Balance']
        records = []
        row_counter = 1

        # Detect header row and capture token X-centers for column alignment
        header_line_idx = -1
        header_tokens: list[tuple[str, float]] = []
        for idx, line in enumerate(structured_lines[:15]):
            line_text = line['text'].lower()
            has_label = any(k in line_text for k in [
                'date', 'txn', 'particulars', 'narration', 'description',
                'account', 'ledger', 'invoice', 'party', 'asset'
            ])
            has_val = any(k in line_text for k in [
                'amount', 'debit', 'credit', 'withdrawal', 'deposit',
                'balance', 'dr', 'cr', 'taxable', 'gst', 'total', 'inr'
            ])
            if has_label and has_val:
                header_line_idx = idx
                expanded_hdr_tokens = []
                for tok in line['tokens']:
                    expanded_hdr_tokens.extend(OriginalOCREngine._split_wide_token(tok, header_mode=True))
                expanded_hdr_tokens.sort(key=lambda t: t['min_x'])

                raw_hdrs = [normalize_financial_header_name(t['text']) for t in expanded_hdr_tokens if t['text'].strip()]
                if len(raw_hdrs) >= 2:
                    seen: dict[str, int] = {}
                    for tok in expanded_hdr_tokens:
                        if not tok['text'].strip():
                            continue
                        norm = normalize_financial_header_name(tok['text'])
                        seen[norm] = seen.get(norm, 0) + 1
                        col_name = norm if seen[norm] == 1 else f"{norm}_{seen[norm]}"
                        header_tokens.append((col_name, tok['center_x']))
                break

        headers = [h for h, _ in header_tokens] if len(header_tokens) >= 2 else default_headers
        numeric_cols = sorted(
            [
                (h, cx) for h, cx in header_tokens
                if any(k in h.lower() for k in ['debit', 'credit', 'withdrawal', 'deposit', 'balance', 'amount', 'taxable', 'gst', 'total', 'inr', 'dr', 'cr'])
            ],
            key=lambda nc: nc[1],
        )

        data_lines = structured_lines[header_line_idx + 1:] if header_line_idx >= 0 else structured_lines

        DATE_REGEX = re.compile(r'(?<!\d)(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})(?=$|\D)')
        EMBEDDED_AMT_RX = re.compile(r'(?<!\d)(?:\(?₹?\s*(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})\)?|\d+(?:,\d{2,3})*\.\d{1,2})(?=$|\D)')
        REF_TOKEN_RX = re.compile(r'^(?=[a-z0-9-/:\s]*\d)(?:chq|ref|utr|neft|rtgs|imps|vch|pv|rv)[-/:\s]*[a-z0-9]+$', re.IGNORECASE)

        for s_line in data_lines:
            txt = s_line['text'].strip()
            if not txt or len(txt) < 3:
                continue
            low_txt = txt.lower()
            if any(noise in low_txt for noise in ['total', 'brought forward', 'carried forward', 'page ', 'generated on']) and not DATE_REGEX.search(txt):
                continue

            # Expand multi-space wide OCR tokens while preserving proportional X positions
            expanded_tokens: list[dict] = []
            for tok in s_line['tokens']:
                expanded_tokens.extend(OriginalOCREngine._split_wide_token(tok, header_mode=False))

            # Further split tokens that glue a leading date onto text (e.g. '01/04/2025OpeningBalance')
            # or glue multiple monetary amounts into one token
            tokens: list[dict] = []
            for tok in expanded_tokens:
                t_text = tok['text'].strip()
                if not t_text:
                    continue
                if DATE_REGEX.match(t_text):
                    m = DATE_REGEX.match(t_text)
                    d_str = m.group(1)
                    rest = t_text[m.end():].strip()
                    if rest:
                        w = max(1.0, tok['max_x'] - tok['min_x'])
                        split_x = tok['min_x'] + (m.end() / max(1, len(t_text))) * w
                        tokens.append({**tok, 'text': d_str, 'max_x': split_x, 'center_x': (tok['min_x'] + split_x) / 2.0})
                        tokens.append({**tok, 'text': rest, 'min_x': split_x, 'center_x': (split_x + tok['max_x']) / 2.0})
                        continue
                # Split glued multi-amount numeric chunks (e.g., '0.00 150000.00 650000.00')
                if parse_indian_amount(t_text, allow_blank_zero=False) is None:
                    amt_matches = list(EMBEDDED_AMT_RX.finditer(t_text))
                    if len(amt_matches) >= 2 and len(''.join(m.group(0) for m in amt_matches)) >= len(t_text.replace(' ', '')) * 0.7:
                        w = max(1.0, tok['max_x'] - tok['min_x'])
                        tlen = max(1, len(t_text))
                        for m in amt_matches:
                            s_x = tok['min_x'] + (m.start() / tlen) * w
                            e_x = tok['min_x'] + (m.end() / tlen) * w
                            tokens.append({**tok, 'text': m.group(0).strip(), 'min_x': s_x, 'max_x': e_x, 'center_x': (s_x + e_x) / 2.0})
                        continue
                tokens.append(tok)

            date_match = DATE_REGEX.search(txt)
            date_val = date_match.group(1) if date_match else ''

            found_amounts = []
            for t in tokens:
                amt = parse_indian_amount(t['text'], allow_blank_zero=False)
                if amt is not None:
                    found_amounts.append((t, amt))

            if not date_val and not found_amounts:
                label_key = next((h for h in headers if any(k in h.lower() for k in ['particular', 'description', 'account', 'party'])), headers[0])
                if records and len(txt) > 2:
                    records[-1]['raw'][label_key] = f"{records[-1]['raw'].get(label_key, '')} {txt}".strip()
                continue

            row_dict = {h: '' for h in headers}
            date_col = next((h for h in headers if 'date' in h.lower()), None)
            if date_col:
                row_dict[date_col] = date_val

            ref_col = next((h for h in headers if any(k in h.lower() for k in ['chq', 'ref', 'utr', 'voucher'])), None)
            text_tokens = []
            for t in tokens:
                t_str = t['text'].strip()
                if date_val and t_str == date_val:
                    continue
                if parse_indian_amount(t_str, allow_blank_zero=False) is not None:
                    continue
                if ref_col and REF_TOKEN_RX.match(t_str) and not row_dict.get(ref_col):
                    row_dict[ref_col] = t_str
                    continue
                if ref_col and t_str == '-' and not row_dict.get(ref_col):
                    row_dict[ref_col] = '-'
                    continue
                text_tokens.append(t_str)

            # Separate trailing ref codes glued inside text tokens (e.g. 'UTR1001' or 'CHQ4421')
            if ref_col and not row_dict.get(ref_col) and text_tokens:
                cleaned_text_tokens = []
                for seg in " ".join(text_tokens).split():
                    if not row_dict.get(ref_col) and re.match(r'^(?:UTR|CHQ|VCH|PV|RV|REF|IMPS)[A-Z0-9-]{2,}$', seg, re.IGNORECASE):
                        row_dict[ref_col] = seg
                    else:
                        cleaned_text_tokens.append(seg)
                text_tokens = cleaned_text_tokens

            label_col = next(
                (h for h in headers if any(k in h.lower() for k in ['particular', 'description', 'account name', 'party', 'asset'])),
                headers[1] if len(headers) > 1 and 'date' in headers[0].lower() else headers[0]
            )
            row_dict[label_col] = " ".join(text_tokens).strip()

            # Map numeric tokens left-to-right 1:1 when counts match, else nearest unfilled numeric column
            found_amounts.sort(key=lambda pair: pair[0]['center_x'])
            if numeric_cols and found_amounts:
                if len(found_amounts) == len(numeric_cols):
                    for idx_num, (_tok, amt) in enumerate(found_amounts):
                        row_dict[numeric_cols[idx_num][0]] = str(amt)
                else:
                    used_cols = set()
                    for tok, amt in found_amounts:
                        candidates = [nc for nc in numeric_cols if nc[0] not in used_cols] or numeric_cols
                        nearest_col = min(candidates, key=lambda nc: abs(nc[1] - tok['center_x']))[0]
                        used_cols.add(nearest_col)
                        row_dict[nearest_col] = str(amt)
            elif len(found_amounts) == 1:
                amt_val = str(found_amounts[0][1])
                if any(cr in low_txt for cr in ['deposit', 'cr', 'credit', 'by ']) and 'Credit' in row_dict:
                    row_dict['Credit'] = amt_val
                elif 'Debit' in row_dict:
                    row_dict['Debit'] = amt_val
                else:
                    row_dict[headers[-1]] = amt_val
            elif len(found_amounts) == 2:
                if 'Debit' in row_dict and 'Credit' in row_dict and 'Balance' not in [c[0] for c in numeric_cols] and not date_val:
                    row_dict['Debit'] = str(found_amounts[0][1])
                    row_dict['Credit'] = str(found_amounts[1][1])
                else:
                    row_dict['Debit' if 'Debit' in row_dict else headers[-2]] = str(found_amounts[0][1])
                    row_dict['Balance' if 'Balance' in row_dict else headers[-1]] = str(found_amounts[1][1])
            elif len(found_amounts) >= 3:
                if 'Debit' in row_dict:
                    row_dict['Debit'] = str(found_amounts[0][1])
                if 'Credit' in row_dict:
                    row_dict['Credit'] = str(found_amounts[1][1])
                if 'Balance' in row_dict:
                    row_dict['Balance'] = str(found_amounts[2][1])

            records.append({
                'row_index': row_counter,
                'source_location': f"OCR:Line_{row_counter}",
                'raw': row_dict
            })
            row_counter += 1

        detected = classify_document_by_name_and_headers(original_filename or '', headers)
        if detected == 'UNKNOWN':
            detected = 'BANK_STATEMENT'
        return headers, records, detected

    @staticmethod
    def parse_scanned_pdf(file_path: str, max_pages: int = 25, original_filename: str = '') -> dict:
        """
        Renders pages of a scanned / image-only PDF into high-res images and executes RapidOCR.
        """
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(file_path)
        total_pages = min(len(pdf), max_pages)

        all_records = []
        final_headers = ['Date', 'Particulars', 'Chq/Ref No', 'Debit', 'Credit', 'Balance']
        doc_type = 'UNKNOWN'
        summary_metadata: dict = {}

        for p_idx in range(total_pages):
            page = pdf[p_idx]
            pil_image = page.render(scale=2.77).to_pil()
            ocr_items = OriginalOCREngine.process_image(pil_image)
            structured_lines = OriginalOCREngine.structure_ocr_lines(ocr_items)
            if p_idx == 0:
                summary_metadata = OriginalOCREngine.extract_metadata_from_lines(structured_lines)
            headers, records, detected_type = OriginalOCREngine.extract_financial_rows_from_lines(
                structured_lines,
                original_filename=original_filename or os.path.basename(str(file_path)),
            )

            if headers and len(headers) >= 2 and p_idx == 0:
                final_headers = headers
            if detected_type != 'UNKNOWN' and doc_type == 'UNKNOWN':
                doc_type = detected_type

            for r in records:
                r['source_location'] = f"Page_{p_idx + 1}:{r['source_location']}"
                r['row_index'] = len(all_records) + 1
                all_records.append(r)

        if doc_type == 'UNKNOWN':
            doc_type = 'BANK_STATEMENT'

        return {
            'doc_type': doc_type,
            'headers': final_headers,
            'records': all_records,
            'summary_metadata': summary_metadata,
            'is_scanned_pdf': True,
            'total_scanned_pages_processed': total_pages,
            'ocr_engine_used': 'RapidOCR-ONNX'
        }
