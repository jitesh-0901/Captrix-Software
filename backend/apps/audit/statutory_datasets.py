"""
Inbuilt Indian Statutory, Tax, GST, and Audit Reference Datasets.
Provides deterministic master tables for:
1. Income Tax Act, 1961 — TDS & TCS Sections, Rates, and Thresholds
2. CGST Act, 2017 — Section 17(5) Blocked Credit Catalog & Common HSN/SAC Rates
3. Income Tax Rules — Complete Form 3CD 44-Clause Matrix (Section 44AB)
"""

from decimal import Decimal
from typing import Dict, List, Optional, Tuple


TDS_SECTION_MASTER: Dict[str, Dict] = {
    "192": {
        "section": "192",
        "title": "Salary",
        "rate_individual_huf": None,  # Slab rate
        "rate_others": None,
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("250000.00"),
        "keywords": ("salary", "salaries", "payroll", "wages", "director remuneration"),
    },
    "194A": {
        "section": "194A",
        "title": "Interest other than Interest on Securities",
        "rate_individual_huf": Decimal("10.00"),
        "rate_others": Decimal("10.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("5000.00"),  # ₹40,000 for banks/post office
        "keywords": ("interest on loan", "interest paid", "unsecured loan interest", "inter corporate deposit interest", "icd interest"),
    },
    "194C": {
        "section": "194C",
        "title": "Payments to Contractors / Sub-contractors",
        "rate_individual_huf": Decimal("1.00"),
        "rate_others": Decimal("2.00"),
        "single_threshold": Decimal("30000.00"),
        "annual_threshold": Decimal("100000.00"),
        "keywords": ("contractor", "sub-contractor", "subcontractor", "job work", "labour charges", "freight", "transport", "housekeeping", "security service", "catering"),
    },
    "194H": {
        "section": "194H",
        "title": "Commission or Brokerage",
        "rate_individual_huf": Decimal("2.00"),
        "rate_others": Decimal("2.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("15000.00"),
        "keywords": ("commission", "brokerage", "sales commission", "agency commission"),
    },
    "194I(a)": {
        "section": "194I(a)",
        "title": "Rent of Plant, Machinery or Equipment",
        "rate_individual_huf": Decimal("2.00"),
        "rate_others": Decimal("2.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("240000.00"),
        "keywords": ("machinery rent", "equipment hire", "equipment rent", "generator hire", "crane hire"),
    },
    "194I(b)": {
        "section": "194I(b)",
        "title": "Rent of Land, Building or Furniture",
        "rate_individual_huf": Decimal("10.00"),
        "rate_others": Decimal("10.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("240000.00"),
        "keywords": ("office rent", "godown rent", "warehouse rent", "shop rent", "factory rent", "building rent", "lease rent"),
    },
    "194IA": {
        "section": "194IA",
        "title": "Transfer of Certain Immovable Property",
        "rate_individual_huf": Decimal("1.00"),
        "rate_others": Decimal("1.00"),
        "single_threshold": Decimal("5000000.00"),
        "annual_threshold": Decimal("5000000.00"),
        "keywords": ("purchase of land", "purchase of building", "immovable property purchase"),
    },
    "194IB": {
        "section": "194IB",
        "title": "Rent by Certain Individuals / HUF",
        "rate_individual_huf": Decimal("2.00"),
        "rate_others": Decimal("2.00"),
        "single_threshold": Decimal("50000.00"),  # per month
        "annual_threshold": Decimal("600000.00"),
        "keywords": ("residential rent", "individual rent"),
    },
    "194J(a)": {
        "section": "194J(a)",
        "title": "Fees for Technical Services / Call Centre",
        "rate_individual_huf": Decimal("2.00"),
        "rate_others": Decimal("2.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("30000.00"),
        "keywords": ("technical fee", "technical consultancy", "software development", "testing charges", "devops consulting", "it consulting"),
    },
    "194J(b)": {
        "section": "194J(b)",
        "title": "Fees for Professional Services / Royalty / Director Fees",
        "rate_individual_huf": Decimal("10.00"),
        "rate_others": Decimal("10.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("30000.00"),
        "keywords": ("audit fee", "statutory audit", "legal fee", "advocate fee", "professional fee", "professional charges", "consultancy", "director sitting fee", "royalty"),
    },
    "194Q": {
        "section": "194Q",
        "title": "Purchase of Goods (> ₹50 Lakh)",
        "rate_individual_huf": Decimal("0.10"),
        "rate_others": Decimal("0.10"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("5000000.00"),
        "keywords": ("purchase of goods", "raw material purchase", "traded goods purchase"),
    },
    "194R": {
        "section": "194R",
        "title": "Benefit or Perquisite of Business or Profession",
        "rate_individual_huf": Decimal("10.00"),
        "rate_others": Decimal("10.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("20000.00"),
        "keywords": ("business perquisite", "dealer incentive", "gift to dealer", "foreign trip incentive"),
    },
    "194S": {
        "section": "194S",
        "title": "Transfer of Virtual Digital Asset (VDA)",
        "rate_individual_huf": Decimal("1.00"),
        "rate_others": Decimal("1.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("10000.00"),
        "keywords": ("virtual digital asset", "crypto", "vda transfer"),
    },
    "195": {
        "section": "195",
        "title": "Payment to Non-Resident / Foreign Company",
        "rate_individual_huf": Decimal("20.00"),
        "rate_others": Decimal("20.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("0.00"),
        "keywords": ("foreign remittance", "non-resident", "nri payment", "import of service", "aws foreign", "foreign consultancy"),
    },
    "206C(1H)": {
        "section": "206C(1H)",
        "title": "TCS on Sale of Goods (> ₹50 Lakh)",
        "rate_individual_huf": Decimal("0.10"),
        "rate_others": Decimal("0.10"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("5000000.00"),
        "keywords": ("tcs on sales", "tcs collected", "206c(1h)"),
    },
    "206AB": {
        "section": "206AB",
        "title": "Higher TDS for Non-Filers of ITR",
        "rate_individual_huf": Decimal("5.00"),
        "rate_others": Decimal("5.00"),
        "single_threshold": Decimal("0.00"),
        "annual_threshold": Decimal("0.00"),
        "keywords": ("206ab", "non-filer tds", "higher tds"),
    },
}


def match_tds_section(text: str) -> Optional[Dict]:
    """Deterministically matches an expense ledger or narration to an Income Tax TDS/TCS section."""
    if not text:
        return None
    low = str(text).lower().strip()
    for sec_code, meta in TDS_SECTION_MASTER.items():
        if sec_code.lower() in low:
            return meta
    for meta in TDS_SECTION_MASTER.values():
        if any(kw in low for kw in meta["keywords"]):
            return meta
    return None


GST_BLOCKED_CREDIT_17_5_CATALOG: List[Dict] = [
    {
        "clause": "Sec 17(5)(a)",
        "category": "Motor Vehicles (<=13 seats)",
        "hsn_sac_prefixes": ("8703", "8711"),
        "keywords": ("motor car", "passenger vehicle", "car purchase", "two wheeler", "suv", "sedan"),
        "reason": "ITC blocked on motor vehicles for transportation of persons with seating capacity <= 13 (unless used for further supply/training/passenger transport).",
    },
    {
        "clause": "Sec 17(5)(b)(i)",
        "category": "Food, Beverages & Outdoor Catering",
        "hsn_sac_prefixes": ("9963", "2106", "2202"),
        "keywords": ("restaurant", "outdoor catering", "food & beverages", "staff lunch", "team lunch", "hotel food", "snacks", "catering"),
        "reason": "ITC blocked on food and beverages, outdoor catering, beauty treatment, health services, cosmetic and plastic surgery.",
    },
    {
        "clause": "Sec 17(5)(b)(ii)",
        "category": "Club, Health & Fitness Membership",
        "hsn_sac_prefixes": ("9997", "9993"),
        "keywords": ("club membership", "gym membership", "health club", "fitness centre", "golf club"),
        "reason": "ITC blocked on membership of a club, health and fitness centre.",
    },
    {
        "clause": "Sec 17(5)(b)(iii)",
        "category": "Travel Benefits to Employees (LTC/Home Travel)",
        "hsn_sac_prefixes": ("9964",),
        "keywords": ("leave travel", "ltc", "holiday package", "employee vacation"),
        "reason": "ITC blocked on travel benefits extended to employees on vacation such as leave or home travel concession.",
    },
    {
        "clause": "Sec 17(5)(c)",
        "category": "Works Contract for Immovable Property",
        "hsn_sac_prefixes": ("9954",),
        "keywords": ("works contract", "building construction", "civil work", "factory shed construction"),
        "reason": "ITC blocked on works contract services when supplied for construction of an immovable property (other than plant & machinery).",
    },
    {
        "clause": "Sec 17(5)(d)",
        "category": "Goods/Services for Construction on Own Account",
        "hsn_sac_prefixes": ("2523", "7214", "6810"),
        "keywords": ("cement for building", "steel for building", "own account construction", "building renovation"),
        "reason": "ITC blocked on goods or services received for construction of an immovable property on own account.",
    },
    {
        "clause": "Sec 17(5)(g)",
        "category": "Personal Consumption",
        "hsn_sac_prefixes": (),
        "keywords": ("personal expense", "personal use", "director personal", "proprietor personal"),
        "reason": "ITC blocked on goods or services used for personal consumption.",
    },
    {
        "clause": "Sec 17(5)(h)",
        "category": "Lost, Stolen, Destroyed, Written Off or Free Samples",
        "hsn_sac_prefixes": (),
        "keywords": ("free sample", "gift", "goods lost", "stolen goods", "destroyed stock", "written off inventory"),
        "reason": "ITC blocked on goods lost, stolen, destroyed, written off or disposed of by way of gift or free samples.",
    },
    {
        "clause": "Sec 17(5)(ab)",
        "category": "General Insurance, Servicing & Repair of Motor Vehicles",
        "hsn_sac_prefixes": ("9971", "9987"),
        "keywords": ("car insurance", "motor car repair", "vehicle servicing", "car maintenance"),
        "reason": "ITC blocked on services of general insurance, servicing, repair and maintenance relating to blocked motor vehicles.",
    },
]


COMMON_HSN_SAC_RATES: Dict[str, Dict] = {
    "9983": {"description": "Other professional, technical and business services (IT, Audit, Legal, Consulting)", "gst_rate": Decimal("18.00")},
    "9982": {"description": "Legal and accounting services", "gst_rate": Decimal("18.00")},
    "9971": {"description": "Financial and related services", "gst_rate": Decimal("18.00")},
    "9972": {"description": "Real estate services (Commercial Rent)", "gst_rate": Decimal("18.00")},
    "9963": {"description": "Accommodation, food and beverage services", "gst_rate": Decimal("5.00")},
    "9965": {"description": "Goods transport agency (GTA) services", "gst_rate": Decimal("5.00")},
    "9954": {"description": "Construction services / Works contract", "gst_rate": Decimal("18.00")},
    "9987": {"description": "Maintenance, repair and installation services", "gst_rate": Decimal("18.00")},
    "8471": {"description": "Automatic data processing machines (Laptops, Servers, Computers)", "gst_rate": Decimal("18.00")},
    "8703": {"description": "Motor cars and other motor vehicles for transport of persons", "gst_rate": Decimal("28.00")},
    "8504": {"description": "Electrical transformers, UPS and static converters", "gst_rate": Decimal("18.00")},
    "9403": {"description": "Other furniture and parts thereof", "gst_rate": Decimal("18.00")},
}


def detect_gst_blocked_credit(description: str, hsn_sac: str = "") -> Optional[Dict]:
    """Detects potential CGST Section 17(5) blocked ITC from line description or HSN/SAC code."""
    low = str(description or "").lower().strip()
    code = str(hsn_sac or "").strip()
    for entry in GST_BLOCKED_CREDIT_17_5_CATALOG:
        if any(kw in low for kw in entry["keywords"]):
            return entry
        if code and entry["hsn_sac_prefixes"] and any(code.startswith(p) for p in entry["hsn_sac_prefixes"]):
            return entry
    return None


FORM_3CD_ALL_CLAUSES: List[Tuple[str, str, str]] = [
    ("Clause 1", "Name of the Assessee", "Verify legal name as per PAN and Certificate of Incorporation."),
    ("Clause 2", "Address of the Assessee", "Verify registered / principal place of business address."),
    ("Clause 3", "Permanent Account Number (PAN) / Aadhaar", "Verify 10-character PAN / Aadhaar."),
    ("Clause 4", "Indirect Tax Registration Numbers (GSTIN, etc.)", "Verify all GSTINs and registration status across states."),
    ("Clause 5", "Status of the Assessee", "Company, Firm, LLP, Individual, HUF, AOP/BOI."),
    ("Clause 6", "Previous Year", "Verify financial year start and end dates (1 April to 31 March)."),
    ("Clause 7", "Assessment Year", "Verify corresponding Assessment Year."),
    ("Clause 8", "Relevant Clause of Section 44AB", "Verify 44AB(a) turnover, 44AB(b) profession, 44AB(c)-(e) presumptive."),
    ("Clause 8a", "Opting for Special Tax Regime (Sec 115BA/BAA/BAB/BAC/BAD)", "Verify Form 10-IC / 10-ID / 10-IE / 10-IF filing."),
    ("Clause 9", "Details of Partners / Members & Profit Sharing Ratio", "Applicable to Firms/LLPs/AOPs; verify partnership deed changes."),
    ("Clause 10", "Nature of Business or Profession", "Verify NIC / business activity codes and any change during PY."),
    ("Clause 11", "Books of Account Prescribed, Maintained & Examined", "Verify Sec 44AA compliance, ERP/Tally audit trail & server location."),
    ("Clause 12", "Presumptive Income (Sec 44AD/44ADA/44AE/44B/44BB)", "Verify if profits/gains are computed on presumptive basis."),
    ("Clause 13", "Method of Accounting & ICDS Adjustments", "Mercantile vs Cash; ICDS I to X deviation and profit impact."),
    ("Clause 14", "Method of Valuation of Closing Stock (Sec 145A)", "Verify inclusive method adjustment for taxes/duties/cess."),
    ("Clause 15", "Capital Asset Converted into Stock-in-Trade (Sec 45(2))", "Verify FMV on conversion date and cost recorded in books."),
    ("Clause 16", "Amounts Not Credited to P&L (Sec 28 / Proforma / Capital Receipts)", "Verify escalation claims, export incentives, capital receipts."),
    ("Clause 17", "Transfer of Land/Building < Stamp Duty Value (Sec 43CA / 50C)", "Consideration received less than circle rate / stamp duty valuation."),
    ("Clause 18", "Depreciation Allowable under Section 32", "Block-wise WDV, additions (>=180/<180 days), deletions, additional depreciation."),
    ("Clause 19", "Amounts Admissible under Sec 32AC/33AB/35/35AD/35CCD", "Verify R&D, specified business, and weighted deduction certificates."),
    ("Clause 20", "Bonus/Commission to Employees (Sec 36(1)(ii)) & PF/ESI Due Dates (Sec 36(1)(va))", "Verify employee PF/ESI deposit before statutory due dates."),
    ("Clause 21(a)", "Amounts Inadmissible under Section 40(a)", "TDS non-deduction on resident (30%) or non-resident (100%) payments."),
    ("Clause 21(b)", "Amounts Debited to P&L being Capital / Personal / Advertisement", "Personal expenses, capital expenditure, club payments, penalties."),
    ("Clause 21(c)", "Amounts Inadmissible under Sec 40(b)/40(ba)", "Partner remuneration / interest exceeding Sec 40(b) limits."),
    ("Clause 21(d)", "Cash Payments Exceeding ₹10,000 (Section 40A(3))", "Expenditure incurred in cash exceeding statutory threshold under Rule 6DD."),
    ("Clause 21(e)-(i)", "Provision for Gratuity (Sec 40A(7)), Sec 40A(9), Contingent Liabilities, Sec 14A", "Verify disallowance under Sec 14A & Rule 8D for exempt income."),
    ("Clause 22", "Interest & Overdue Payments to MSME (Section 43B(h) & Sec 23 MSMED Act)", "Amounts inadmissible for Micro/Small supplier overdue >15/45 days."),
    ("Clause 23", "Payments to Specified Persons (Section 40A(2)(b))", "Verify arm's length reasonableness of related-party payments."),
    ("Clause 24", "Deemed Profits under Sec 32AC / 33AB / 33ABA / 33AC", "Verify withdrawal from special reserves or sale of asset."),
    ("Clause 25", "Profits Chargeable to Tax under Section 41", "Recovery of bad debts, cessation/remission of trading liability."),
    ("Clause 26", "Payments Subject to Section 43B (Statutory Liabilities)", "Taxes, duties, cess, bonus, leave encashment paid on or before ITR due date."),
    ("Clause 27", "CENVAT / GST Input Tax Credit & Prior Period Items", "Verify ITC availed/utilized and prior period income/expenditure."),
    ("Clause 28", "Property Received without/inadequate Consideration (Sec 56(2)(viia))", "Verify unquoted shares received by firm/company."),
    ("Clause 29", "Share Issue Premium > FMV (Sec 56(2)(viib)) & Sec 56(2)(x)", "Verify valuation report under Rule 11UA where applicable."),
    ("Clause 29A / 29B", "Advance Forfeited (Sec 56(2)(ix)) & Gifts > ₹50,000 (Sec 56(2)(x))", "Verify forfeited capital advances and immovable/movable property."),
    ("Clause 30 / 30A / 30B / 30C", "Hundi Borrowing (69D), Transfer Pricing (92CE), Thin Cap (94B), GAAR", "Verify primary/secondary TP adjustments & >₹1 Cr interest limit."),
    ("Clause 31", "Acceptance/Repayment of Loans/Deposits in Cash > ₹20,000 (Sec 269SS/269T/269ST)", "Receipt or repayment of loans/deposits or cash receipts >= ₹2,00,000."),
    ("Clause 32", "Brought Forward Losses / Unabsorbed Depreciation & Sec 79 Change in Shareholding", "Verify loss schedule, MAT credit, and >49% shareholding change."),
    ("Clause 33", "Chapter VI-A & Section 10AA / 10A Deductions", "Verify 80JJAA, 80G, 80IC/80IE eligibility and Form 10CCB/10DA."),
    ("Clause 34", "TDS/TCS Deduction, Deposit and Quarterly Statement Compliance", "Audit of tax deduction, challan deposit, Form 24Q/26Q/27Q & late fees."),
    ("Clause 35", "Quantitative Details of Principal Items (Trading / Manufacturing)", "Opening stock, purchases, sales, closing stock, and yield/shortage."),
    ("Clause 36 / 36A", "Tax on Distributed Profits (115-O) & Deemed Dividend (Sec 2(22)(e))", "Verify loans/advances to substantial shareholders."),
    ("Clause 37 / 38 / 39", "Cost Audit Report, Central Excise Audit, Service Tax / Special Audit", "Verify qualifications in cost/special audit reports."),
    ("Clause 40", "Accounting Ratios (Turnover, GP%, NP%, Stock/Turnover, Material Consumed%)", "Compare Current Year vs Preceding Year ratios."),
    ("Clause 41", "Details of Demand Raised or Refund Issued under Other Tax Laws", "Verify GST, Customs, Excise, VAT demands/refunds."),
    ("Clause 42", "Statement of Financial Transactions (SFT Form 61A / 61B)", "Verify reporting obligations under Sec 285BA."),
    ("Clause 43", "Country-by-Country Report (CbCR Form 3CEAC/3CEAD)", "Verify Sec 286 international group reporting."),
    ("Clause 44", "Breakup of Total Expenditure under GST (Registered vs Unregistered)", "Reconcile P&L expenditure with GST-registered, composition, exempt & non-GST."),
]
