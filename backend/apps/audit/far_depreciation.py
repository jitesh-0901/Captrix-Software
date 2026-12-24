from decimal import Decimal
from datetime import date, datetime
from typing import List, Dict, Any, Optional
from apps.companies.models import Engagement
from apps.audit.models import FixedAsset, ExceptionItem, ExceptionSeverity, ExceptionStatus
from apps.accounting.models import LedgerAccount, Transaction

class FixedAssetAuditEngine:
    """
    Automated audit engine for Fixed Assets (PPE), Fixed Asset Register (FAR) scrutiny,
    and Dual Depreciation Recalculation (Companies Act 2013 Schedule II vs Income Tax Act Section 32).
    """

    # Standard Companies Act Schedule II Useful Lives (in Years) — Expanded 18-Class Dataset
    SCHEDULE_II_USEFUL_LIVES = {
        'PLANT & MACHINERY': Decimal('15.0'),
        'CONTINUOUS PROCESS PLANT': Decimal('25.0'),
        'COMPUTERS & SERVERS': Decimal('3.0'),
        'SERVERS & NETWORKING': Decimal('6.0'),
        'LAPTOPS & END-USER DEVICES': Decimal('3.0'),
        'OFFICE EQUIPMENT': Decimal('5.0'),
        'FURNITURE & FIXTURES': Decimal('10.0'),
        'BUILDINGS (RCC)': Decimal('60.0'),
        'BUILDINGS (FACTORY / INDUSTRIAL)': Decimal('30.0'),
        'TEMPORARY STRUCTURES': Decimal('3.0'),
        'VEHICLES': Decimal('8.0'),
        'MOTOR BUSES & LORRIES (HIRE)': Decimal('6.0'),
        'ELECTRICAL INSTALLATIONS': Decimal('10.0'),
        'SOLAR & RENEWABLE ENERGY': Decimal('15.0'),
        'POLLUTION CONTROL EQUIPMENT': Decimal('15.0'),
        'SCIENTIFIC & LAB EQUIPMENT': Decimal('10.0'),
        'EARTHMOVING & CONSTRUCTION EQUIPMENT': Decimal('12.0'),
        'INTANGIBLE ASSETS / SOFTWARE': Decimal('5.0'),
        'LEASEHOLD IMPROVEMENTS / ROU ASSET': Decimal('5.0'),
    }

    # Income Tax Act Section 32 Block Depreciation Rates (%)
    SECTION_32_RATES = {
        'PLANT & MACHINERY': Decimal('15.0'),
        'CONTINUOUS PROCESS PLANT': Decimal('15.0'),
        'COMPUTERS & SERVERS': Decimal('40.0'),
        'SERVERS & NETWORKING': Decimal('40.0'),
        'LAPTOPS & END-USER DEVICES': Decimal('40.0'),
        'OFFICE EQUIPMENT': Decimal('15.0'),
        'FURNITURE & FIXTURES': Decimal('10.0'),
        'BUILDINGS (RCC)': Decimal('10.0'),
        'BUILDINGS (FACTORY / INDUSTRIAL)': Decimal('10.0'),
        'TEMPORARY STRUCTURES': Decimal('40.0'),
        'VEHICLES': Decimal('15.0'),
        'MOTOR BUSES & LORRIES (HIRE)': Decimal('30.0'),
        'ELECTRICAL INSTALLATIONS': Decimal('10.0'),
        'SOLAR & RENEWABLE ENERGY': Decimal('40.0'),
        'POLLUTION CONTROL EQUIPMENT': Decimal('40.0'),
        'SCIENTIFIC & LAB EQUIPMENT': Decimal('15.0'),
        'EARTHMOVING & CONSTRUCTION EQUIPMENT': Decimal('15.0'),
        'INTANGIBLE ASSETS / SOFTWARE': Decimal('25.0'),
        'LEASEHOLD IMPROVEMENTS / ROU ASSET': Decimal('10.0'),
    }

    @classmethod
    def normalize_asset_category(cls, cat_raw: str) -> Optional[str]:
        """Normalizes raw FAR asset class names into canonical Schedule II / Section 32 categories."""
        c = str(cat_raw or '').upper().strip()
        if not c:
            return 'PLANT & MACHINERY'
        if c in cls.SCHEDULE_II_USEFUL_LIVES:
            return c
        if any(k in c for k in ('SOFTWARE', 'INTANGIBLE', 'PATENT', 'TRADEMARK', 'LICENSE', 'ERP')):
            return 'INTANGIBLE ASSETS / SOFTWARE'
        if any(k in c for k in ('ROU', 'RIGHT OF USE', 'RIGHT-OF-USE', 'LEASEHOLD')):
            return 'LEASEHOLD IMPROVEMENTS / ROU ASSET'
        if any(k in c for k in ('LAPTOP', 'NOTEBOOK', 'DESKTOP', 'WORKSTATION', 'MACBOOK', 'END-USER', 'END USER')):
            return 'LAPTOPS & END-USER DEVICES'
        if 'COMPUTER' in c or 'SERVER' in c or c.startswith('IT') or '_IT' in c or 'IT_' in c or c == 'IT':
            return 'COMPUTERS & SERVERS'
        if any(k in c for k in ('SOLAR', 'WINDMILL', 'RENEWABLE', 'BIOMASS')):
            return 'SOLAR & RENEWABLE ENERGY'
        if any(k in c for k in ('POLLUTION', 'EFFLUENT', 'ETP', 'STP')):
            return 'POLLUTION CONTROL EQUIPMENT'
        if any(k in c for k in ('ELECTRICAL', 'TRANSFORMER', 'DG SET', 'GENERATOR', 'WIRING', 'UPS')):
            return 'ELECTRICAL INSTALLATIONS'
        if any(k in c for k in ('TEMPORARY', 'WOODEN SHED', 'PORTACABIN')):
            return 'TEMPORARY STRUCTURES'
        if any(k in c for k in ('FACTORY', 'INDUSTRIAL BUILDING', 'WORKSHOP', 'SHED', 'GODOWN', 'WAREHOUSE')):
            return 'BUILDINGS (FACTORY / INDUSTRIAL)'
        if 'BUILDING' in c:
            return 'BUILDINGS (RCC)'
        if any(k in c for k in ('LORRY', 'LORRIES', 'BUS', 'TAXI', 'HIRE', 'COMMERCIAL VEHICLE', 'TRUCK')):
            return 'MOTOR BUSES & LORRIES (HIRE)'
        if any(k in c for k in ('VEHICLE', 'CAR', 'BIKE', 'SCOOTER', 'SUV', 'SEDAN')):
            return 'VEHICLES'
        if any(k in c for k in ('LAB', 'SCIENTIFIC', 'TESTING', 'ANALYZER', 'MEDICAL')):
            return 'SCIENTIFIC & LAB EQUIPMENT'
        if any(k in c for k in ('CRANE', 'EXCAVATOR', 'FORKLIFT', 'EARTHMOVING', 'JCB', 'BULLDOZER')):
            return 'EARTHMOVING & CONSTRUCTION EQUIPMENT'
        if 'FURNITURE' in c or 'FIXTURE' in c:
            return 'FURNITURE & FIXTURES'
        if 'OFFICE' in c or 'PRINTER' in c or 'SCANNER' in c or 'AIR CONDITIONER' in c:
            return 'OFFICE EQUIPMENT'
        if 'CONTINUOUS' in c:
            return 'CONTINUOUS PROCESS PLANT'
        if 'PLANT' in c or 'MACHINERY' in c or 'MACHINE' in c:
            return 'PLANT & MACHINERY'
        return None

    @staticmethod
    def _parse_date(value):
        for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%d.%m.%Y'):
            try:
                return datetime.strptime(str(value).strip(), fmt).date()
            except (ValueError, TypeError):
                continue
        return None

    @classmethod
    def import_and_validate_far(
        cls,
        engagement: Engagement,
        far_records: List[Dict[str, Any]],
        document=None
    ) -> Dict[str, Any]:
        """
        Parses FAR records, validates asset uniqueness, recalculates dual depreciation,
        and detects potential duplicate assets or date discrepancies.
        """
        FixedAsset.objects.filter(engagement=engagement).delete()
        ExceptionItem.objects.filter(
            engagement=engagement,
            rule_code__in=['RULE_FAR_DUPLICATE_ASSET', 'RULE_FAR_ZERO_COST', 'RULE_FAR_INVALID_DATE', 'RULE_FAR_INPUT_INCOMPLETE'],
        ).delete()

        created_assets = []
        seen_ids = set()
        seen_combos = {} # (name, cost, date) -> asset_id
        duplicates_detected = []
        zero_cost_detected = []
        invalid_dates_detected = []
        discrepancies = []
        input_quality_issues = []

        total_cost = Decimal('0.00')
        total_sch_ii_dep = Decimal('0.00')
        total_sec_32_dep = Decimal('0.00')

        fy_start = engagement.financial_year.start_date
        fy_end = engagement.financial_year.end_date

        def get_field(record, keys, default=''):
            for k in keys:
                if k in record and record[k] is not None and str(record[k]).strip() != '':
                    return str(record[k]).strip()
                k_clean = k.lower().replace('_', ' ')
                for rk, rv in record.items():
                    if str(rk).strip().lower().replace('_', ' ') == k_clean:
                        if rv is not None and str(rv).strip() != '':
                            return str(rv).strip()
            return default

        for idx, rec in enumerate(far_records, start=1):
            row_source_ref = str(rec.get('_source_reference') or f"FAR_Row_{idx}")[:255]
            raw_id = get_field(rec, ['asset_id', 'Asset_ID', 'Asset ID', 'Asset Code', 'Code'], f"FA-{idx:04d}")
            name = get_field(rec, ['asset_name', 'Asset_Description', 'Asset Description', 'Asset Name', 'Particulars', 'Description'], f"Asset {idx}")
            cat_raw = get_field(rec, ['category', 'Asset_Category', 'Asset Category', 'Asset Class', 'Category'], 'PLANT & MACHINERY').upper()
            normalized_cat = cls.normalize_asset_category(cat_raw)
            if normalized_cat:
                category = normalized_cat
            else:
                category = cat_raw
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': f'Unmapped asset category: {cat_raw}'})
            
            raw_cost = get_field(rec, [
                'cost', 'Cost_INR', 'cost_inr', 'Capitalized_Cost_INR', 'original_cost', 'Original Cost',
                'Gross Block (INR)', 'Gross Block', 'Cost', 'Purchase Cost', 'Purchase_Cost',
                'Purchase Price', 'Gross Value', 'Gross_Value', 'Acquisition Cost',
                'Acquisition_Cost', 'Cost of Asset', 'Total Cost', 'Asset Cost'
            ]).replace(',', '').replace('₹', '').replace(' ', '').strip()
            try:
                cost = Decimal(raw_cost) if raw_cost else Decimal('0.00')
                if not cost.is_finite():
                    raise ValueError('non-finite cost')
            except Exception:
                cost = Decimal('0.00')
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Acquisition cost is invalid; zero substituted for provisional calculation.'})
            if not raw_cost:
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Acquisition cost is missing; zero substituted for provisional calculation.'})

            if cost <= Decimal('0.00'):
                zero_cost_detected.append({'asset_id': raw_id, 'name': name, 'source_reference': row_source_ref})

            raw_acc = get_field(rec, ['accumulated_depreciation', 'Opening_Accumulated_Depreciation_INR', 'Accumulated Depreciation', 'Opening Dep', 'Accumulated Dep']).replace(',', '').replace('₹', '').replace(' ', '').strip()
            try:
                acc_dep = Decimal(raw_acc) if raw_acc else Decimal('0.00')
                if not acc_dep.is_finite():
                    raise ValueError('non-finite accumulated depreciation')
            except Exception:
                acc_dep = Decimal('0.00')
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Accumulated depreciation is invalid; zero substituted provisionally.'})

            raw_booked = get_field(rec, [
                'booked_depreciation', 'book_depreciation', 'Book_Depreciation', 'Book Depreciation',
                'Current_Year_Depreciation_Booked_INR', 'current_year_depreciation_booked_inr',
                'Booked_Depreciation_INR', 'booked_depreciation_inr',
                'Depreciation_Charged', 'Current_Year_Depreciation', 'Depreciation_for_the_Year',
                'Depreciation_FY', 'Book Dep', 'Depn Book', 'Depreciation', 'Book Depn'
            ]).replace(',', '').replace('₹', '').replace(' ', '').strip()
            try:
                booked_dep_item = Decimal(raw_booked) if raw_booked else Decimal('0.00')
                if not booked_dep_item.is_finite():
                    raise ValueError('non-finite booked depreciation')
            except Exception:
                booked_dep_item = Decimal('0.00')
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Booked depreciation is invalid; zero substituted provisionally.'})

            location = get_field(rec, ['location', 'Location', 'Site', 'Plant'], 'Main Facility')

            raw_acq = get_field(rec, ['acquisition_date', 'Acquisition_Date', 'In_Service_Date', 'in_service_date', 'Purchase Date', 'Date of Purchase', 'Date of Capitalization', 'Capitalization Date', 'Date', 'date'])
            if raw_acq:
                acq_date = cls._parse_date(raw_acq.split()[0])
                if not acq_date:
                    acq_date = fy_start
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Acquisition date is invalid; reporting period start substituted.'})
            else:
                acq_date = fy_start
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Acquisition date is missing; reporting period start substituted.'})

            raw_put = get_field(rec, ['put_to_use_date', 'Put_To_Use_Date', 'Put to Use Date', 'Date of Put to Use', 'In_Service_Date', 'in_service_date', 'Capitalization Date', 'Date', 'date'])
            if raw_put:
                put_to_use = cls._parse_date(raw_put.split()[0])
                if not put_to_use:
                    put_to_use = acq_date
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Put-to-use date is invalid; acquisition date substituted.'})
            else:
                put_to_use = acq_date
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Put-to-use date is missing; acquisition date substituted.'})

            # Date sequence and reporting period validation
            if acq_date > fy_end:
                invalid_dates_detected.append({'asset_id': raw_id, 'reason': f"Acquisition date {acq_date} occurs after FY end {fy_end}", 'source_reference': row_source_ref})
            if put_to_use > fy_end:
                invalid_dates_detected.append({'asset_id': raw_id, 'reason': f"Put-to-use date {put_to_use} occurs after FY end {fy_end}", 'source_reference': row_source_ref})
            if put_to_use < acq_date:
                invalid_dates_detected.append({'asset_id': raw_id, 'reason': f"Put-to-use date {put_to_use} precedes acquisition date {acq_date}", 'source_reference': row_source_ref})

            # Duplicate ID check
            is_dup = False
            if raw_id in seen_ids:
                is_dup = True
                duplicates_detected.append({'asset_id': raw_id, 'reason': 'Duplicate Asset Identifier', 'source_reference': row_source_ref})
            seen_ids.add(raw_id)

            # Duplicate asset candidate check (same name, exact cost, same acquisition date)
            combo_key = (name.lower(), cost, acq_date)
            if combo_key in seen_combos:
                is_dup = True
                duplicates_detected.append({
                    'asset_id': raw_id,
                    'original_id': seen_combos[combo_key],
                    'reason': f"Exact duplicate candidate with {seen_combos[combo_key]} (Cost: ₹{cost})",
                    'source_reference': row_source_ref,
                })
            else:
                seen_combos[combo_key] = raw_id

            # Determine useful life and Section 32 rate (with explicit record overrides)
            raw_life = get_field(rec, ['useful_life_years', 'Useful_Life_Years', 'Sch II Life (Yrs)', 'Useful Life', 'Life (Years)'])
            if raw_life:
                try:
                    useful_life = Decimal(str(raw_life).strip())
                except Exception:
                    useful_life = cls.SCHEDULE_II_USEFUL_LIVES.get(category, Decimal('5.0'))
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Useful life is invalid; category-based life used provisionally.'})
            else:
                useful_life = cls.SCHEDULE_II_USEFUL_LIVES.get(category, Decimal('5.0'))
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Useful life is not provided; category-based life used provisionally.'})

            raw_sec32 = get_field(rec, ['sec_32_rate', 'Depreciation_Rate_Percent', 'Sec 32 Block Rate', 'Section 32 Rate', 'IT Rate'])
            if raw_sec32:
                try:
                    sec_32_rate = Decimal(str(raw_sec32).replace('%', '').strip())
                except Exception:
                    sec_32_rate = cls.SECTION_32_RATES.get(category, Decimal('15.0'))
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Income-tax depreciation rate is invalid; category default used provisionally.'})
            else:
                sec_32_rate = cls.SECTION_32_RATES.get(category, Decimal('15.0'))

            # Parse residual value / percentage
            raw_res_pct = get_field(rec, ['residual_pct', 'Residual_Pct', 'Residual %', 'Residual Percentage', 'Scrap %', 'Scrap_Pct'])
            raw_res_val = get_field(rec, ['residual_value', 'Residual_Value', 'Residual_Value_INR', 'residual_value_inr', 'Residual Value', 'Scrap Value', 'Scrap_Value', 'Salvage Value'])
            if raw_res_pct:
                try:
                    residual_pct = Decimal(str(raw_res_pct).replace('%', '').strip())
                    salvage_value = (cost * (residual_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
                except Exception:
                    residual_pct = Decimal('5.00')
                    salvage_value = (cost * Decimal('0.05')).quantize(Decimal('0.01'))
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Residual percentage is invalid; 5% used provisionally.'})
            elif raw_res_val:
                try:
                    salvage_value = Decimal(str(raw_res_val).replace(',', '').replace('₹', '').strip()).quantize(Decimal('0.01'))
                    residual_pct = ((salvage_value / cost) * Decimal('100.0')).quantize(Decimal('0.01')) if cost > Decimal('0.00') else Decimal('5.00')
                except Exception:
                    residual_pct = Decimal('5.00')
                    salvage_value = (cost * Decimal('0.05')).quantize(Decimal('0.01'))
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Residual value is invalid; 5% used provisionally.'})
            else:
                residual_pct = Decimal('5.00')
                salvage_value = (cost * Decimal('0.05')).quantize(Decimal('0.01'))
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Residual value is not provided; 5% assumption used provisionally.'})

            dep_method = get_field(rec, ['depreciation_method', 'Depreciation_Method', 'Depreciation Method', 'Method', 'method'], 'SLM').upper()
            if not get_field(rec, ['depreciation_method', 'Depreciation_Method', 'Depreciation Method', 'Method', 'method']):
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Book depreciation method is unspecified; SLM assumption used provisionally.'})
            if not get_field(rec, ['depreciation_framework', 'Framework', 'Accounting Framework']):
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Applicable book depreciation framework is unspecified.'})

            # Recalculate Schedule II Depreciation
            total_days_in_fy = (fy_end - fy_start).days + 1
            days_in_fy = Decimal(str(max(1, total_days_in_fy)))

            if useful_life <= Decimal('0.0'):
                input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Useful life must be greater than zero; category-based life used provisionally.'})
                useful_life = cls.SCHEDULE_II_USEFUL_LIVES.get(category, Decimal('5.0'))

            max_depreciable_life = max(Decimal('0.00'), cost - salvage_value)
            remaining_headroom = max(Decimal('0.00'), max_depreciable_life - acc_dep)

            if put_to_use > fy_end:
                proportion = Decimal('0.0')
                computed_sch_ii_dep = Decimal('0.00')
                computed_sec_32_dep = Decimal('0.00')
            elif remaining_headroom <= Decimal('0.00'):
                proportion = Decimal('0.0')
                computed_sch_ii_dep = Decimal('0.00')
                computed_sec_32_dep = Decimal('0.00')
            else:
                if put_to_use > fy_start:
                    active_days = Decimal(str(max(0, (fy_end - put_to_use).days + 1)))
                    proportion = active_days / days_in_fy
                else:
                    proportion = Decimal('1.0')

                if 'WDV' in dep_method:
                    raw_book_wdv_rate = get_field(rec, ['book_wdv_rate', 'book_depreciation_rate', 'Book WDV Rate', 'Book Depreciation Rate'])
                    if not raw_book_wdv_rate:
                        input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Book WDV method requires an explicit book depreciation rate; no tax rate is substituted.'})
                        computed_sch_ii_dep = Decimal('0.00')
                    else:
                        try:
                            book_wdv_rate = Decimal(raw_book_wdv_rate.replace('%', '').strip()) / Decimal('100.0')
                            if not book_wdv_rate.is_finite() or book_wdv_rate <= 0 or book_wdv_rate > 1:
                                raise ValueError('Invalid WDV rate')
                            opening_book_wdv = max(Decimal('0.00'), cost - acc_dep)
                            annual_wdv = (opening_book_wdv * book_wdv_rate * proportion).quantize(Decimal('0.01'))
                            computed_sch_ii_dep = min(remaining_headroom, annual_wdv)
                        except Exception:
                            computed_sch_ii_dep = Decimal('0.00')
                            input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Book WDV rate is invalid; no book depreciation calculated.'})
                elif dep_method in ('SLM', 'STRAIGHT LINE', 'STRAIGHT-LINE'):
                    annual_slm_dep = max_depreciable_life / useful_life
                    computed_sch_ii_dep = min(remaining_headroom, (annual_slm_dep * proportion).quantize(Decimal('0.01')))
                else:
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': f'Unsupported book depreciation method {dep_method}; no book depreciation calculated.'})
                    computed_sch_ii_dep = Decimal('0.00')

                # Recalculate Income Tax Section 32 Depreciation
                if acq_date >= fy_start and put_to_use >= fy_start:
                    days_used = (fy_end - put_to_use).days + 1
                    half_rate_factor = Decimal('0.5') if days_used < 180 else Decimal('1.0')
                    effective_sec_32_rate = (sec_32_rate / Decimal('100.0')) * half_rate_factor
                    computed_sec_32_dep = (cost * effective_sec_32_rate).quantize(Decimal('0.01'))
                else:
                    computed_sec_32_dep = Decimal('0.00')
                    input_quality_issues.append({'asset_id': raw_id, 'source_reference': row_source_ref, 'issue': 'Existing-asset Section 32 depreciation needs tax block opening WDV and block-level movements; book accumulated depreciation was not substituted.'})

            carrying_amt = max(salvage_value if cost > 0 else Decimal('0.00'), cost - acc_dep - computed_sch_ii_dep)

            total_cost += cost
            total_sch_ii_dep += computed_sch_ii_dep
            total_sec_32_dep += computed_sec_32_dep

            asset_dep_variance = abs(computed_sch_ii_dep - booked_dep_item)

            asset_obj = FixedAsset.objects.create(
                engagement=engagement,
                asset_id=raw_id,
                asset_name=name,
                category=category,
                acquisition_date=acq_date,
                put_to_use_date=put_to_use,
                original_cost=cost,
                useful_life_years=useful_life,
                residual_pct=residual_pct,
                sch_ii_depreciation=computed_sch_ii_dep,
                sec_32_rate=sec_32_rate,
                sec_32_depreciation=computed_sec_32_dep,
                booked_depreciation=booked_dep_item,
                depreciation_variance=asset_dep_variance,
                accumulated_depreciation=acc_dep + computed_sch_ii_dep,
                carrying_amount=carrying_amt,
                location=location,
                is_duplicate_candidate=is_dup,
                source_reference=row_source_ref
            )
            created_assets.append(asset_obj)

        # Flag duplicate candidates in Exceptions
        if duplicates_detected:
            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code="RULE_FAR_DUPLICATE_ASSET",
                title=f"Potential Duplicate Assets Identified in FAR ({len(duplicates_detected)} instances)",
                category="CARO_2020",
                severity=ExceptionSeverity.HIGH,
                amount_involved=Decimal('0.00'),
                explanation=f"Identified {len(duplicates_detected)} duplicate asset records or duplicate asset identifiers in Fixed Asset Register.",
                recommended_action="Physically verify physical tag numbers and reconcile FAR against purchase invoices to eliminate redundant capitalizations.",
                source_reference=";".join(str(item.get('source_reference', 'FAR_Row_unknown')) for item in duplicates_detected)[:255]
            )

        # Flag zero-cost assets in Exceptions
        if zero_cost_detected:
            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code="RULE_FAR_ZERO_COST",
                title=f"Assets Recorded with Zero Cost in FAR ({len(zero_cost_detected)} items)",
                category="ACCURACY",
                severity=ExceptionSeverity.HIGH,
                amount_involved=Decimal('0.00'),
                explanation=f"{len(zero_cost_detected)} assets are recorded with zero acquisition cost in the Fixed Asset Register.",
                recommended_action="Inspect capitalization vouchers and vendor purchase invoices to establish actual historical cost.",
                source_reference=";".join(str(item.get('source_reference', 'FAR_Row_unknown')) for item in zero_cost_detected)[:255]
            )

        # Flag invalid dates / reporting-period mismatches in Exceptions
        if invalid_dates_detected:
            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code="RULE_FAR_INVALID_DATE",
                title=f"Asset Date Sequencing or Reporting Period Anomaly ({len(invalid_dates_detected)} items)",
                category="ACCURACY",
                severity=ExceptionSeverity.HIGH,
                amount_involved=Decimal('0.00'),
                explanation=f"Identified {len(invalid_dates_detected)} date discrepancies in FAR (future capitalization dates or put-to-use preceding acquisition).",
                recommended_action="Verify asset commissioning certificates and capitalization dates against plant inspection records.",
                source_reference=";".join(str(item.get('source_reference', 'FAR_Row_unknown')) for item in invalid_dates_detected)[:255]
            )

        # Compare recalculated Schedule II depreciation against Depreciation Ledger in Books
        dep_ledgers = LedgerAccount.objects.filter(
            company=engagement.company,
            coa__schedule_iii_group='DEPRECIATION_AMORT'
        )
        book_dep = sum((l.closing_balance for l in dep_ledgers), Decimal('0.00'))
        dep_variance = abs(total_sch_ii_dep - book_dep)

        if dep_variance > Decimal('1000.00'):
            ExceptionItem.objects.filter(engagement=engagement, rule_code="RULE_DEPRECIATION_VARIANCE").delete()
            from apps.reporting.models import ProposedAdjustment, AdjustmentStatus
            is_overstated = book_dep > total_sch_ii_dep
            if is_overstated:
                aje_reason = (
                    f"Book depreciation (₹{book_dep:,.2f}) exceeds recalculated Schedule II depreciation "
                    f"(₹{total_sch_ii_dep:,.2f}) by ₹{dep_variance:,.2f}; reverse excess depreciation."
                )
                aje_entries = [
                    {'account': 'Accumulated Depreciation (PPE)', 'debit': str(dep_variance), 'credit': '0.00'},
                    {'account': 'Depreciation Expense (P&L)', 'debit': '0.00', 'credit': str(dep_variance)},
                ]
                aje_pnl_impact = dep_variance
            else:
                aje_reason = (
                    f"Recalculated Schedule II depreciation (₹{total_sch_ii_dep:,.2f}) exceeds booked "
                    f"depreciation (₹{book_dep:,.2f}) by ₹{dep_variance:,.2f}."
                )
                aje_entries = [
                    {'account': 'Depreciation Expense (P&L)', 'debit': str(dep_variance), 'credit': '0.00'},
                    {'account': 'Accumulated Depreciation (PPE)', 'debit': '0.00', 'credit': str(dep_variance)},
                ]
                aje_pnl_impact = -dep_variance

            aje, _ = ProposedAdjustment.objects.update_or_create(
                engagement=engagement,
                adjustment_number="AJE-01",
                defaults={
                    'title': "Depreciation Adjustment (Schedule II Recalculation)",
                    'reason': aje_reason,
                    'journal_entries': aje_entries,
                    'total_debit': dep_variance,
                    'total_credit': dep_variance,
                    'is_balanced': True,
                    'pnl_impact': aje_pnl_impact,
                    'status': AdjustmentStatus.PROPOSED,
                    'is_posted': False,
                },
            )

            if aje and aje.is_posted:
                init_status = ExceptionStatus.AJE_POSTED
            elif aje and aje.status == AdjustmentStatus.APPROVED_BY_PARTNER:
                init_status = ExceptionStatus.IN_REVIEW
            elif aje:
                init_status = ExceptionStatus.AJE_PROPOSED
            else:
                init_status = ExceptionStatus.OPEN

            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code="RULE_DEPRECIATION_VARIANCE",
                title=f"Depreciation Variance: Schedule II (₹{total_sch_ii_dep:,.2f}) vs Books (₹{book_dep:,.2f})",
                category="ACCURACY",
                severity=ExceptionSeverity.HIGH,
                status=init_status,
                amount_involved=dep_variance,
                explanation=(
                    f"Recalculated Companies Act 2013 Schedule II depreciation based on asset-wise useful lives "
                    f"is ₹{total_sch_ii_dep:,.2f}, whereas recorded depreciation in general ledger is ₹{book_dep:,.2f}. "
                    f"Unexplained variance of ₹{dep_variance:,.2f}."
                ),
                recommended_action=f"Post proposed adjusting journal entry ({aje.adjustment_number}) for depreciation variance or adjust asset-wise useful life parameters in FAR.",
                source_reference=(
                    ";".join([a.source_reference for a in created_assets if a.source_reference] + [l.source_reference for l in dep_ledgers if l.source_reference])[:255]
                    or "FAR_Depreciation_Recalculation"
                )
            )
        else:
            ExceptionItem.objects.filter(engagement=engagement, rule_code="RULE_DEPRECIATION_VARIANCE").delete()

        assets_with_variance = [a for a in created_assets if a.depreciation_variance > Decimal('0.00')]
        grouped_input_issues: Dict[tuple, List[str]] = {}
        for issue in input_quality_issues:
            key = (issue['asset_id'], issue['source_reference'])
            grouped_input_issues.setdefault(key, []).append(issue['issue'])
        for (asset_id, src_ref), issue_msgs in grouped_input_issues.items():
            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code='RULE_FAR_INPUT_INCOMPLETE',
                title=f"Depreciation input requires review: {asset_id}",
                category='ACCURACY',
                severity=ExceptionSeverity.HIGH,
                amount_involved=Decimal('0.00'),
                explanation=' '.join(dict.fromkeys(issue_msgs)),
                recommended_action='Confirm the asset register value and the applicable accounting framework with source evidence and professional review.',
                source_reference=src_ref,
            )
        return {
            'total_assets': len(created_assets),
            'total_gross_block': str(total_cost),
            'recalculated_schedule_ii_depreciation': str(total_sch_ii_dep),
            'recalculated_section_32_it_depreciation': str(total_sec_32_dep),
            'book_depreciation': str(book_dep),
            'depreciation_variance': str(dep_variance),
            'duplicate_candidates_count': len(duplicates_detected),
            'zero_cost_assets_count': len(zero_cost_detected),
            'invalid_dates_count': len(invalid_dates_detected),
            'assets_with_variance_count': len(assets_with_variance),
            'is_depreciation_reconciled': dep_variance <= Decimal('100.00') and not input_quality_issues,
            'calculation_status': 'REVIEW_REQUIRED' if input_quality_issues else 'CALCULATED_FROM_PROVIDED_INPUTS',
            'input_quality_issues': input_quality_issues,
            'asset_wise_depreciation': [
                {
                    'asset_id': a.asset_id,
                    'name': a.asset_name,
                    'cost': str(a.original_cost),
                    'residual_pct': str(a.residual_pct),
                    'useful_life': str(a.useful_life_years),
                    'sch_ii_depreciation': str(a.sch_ii_depreciation),
                    'sec_32_depreciation': str(a.sec_32_depreciation),
                    'booked_depreciation': str(a.booked_depreciation),
                    'depreciation_variance': str(a.depreciation_variance)
                }
                for a in created_assets
            ]
        }
