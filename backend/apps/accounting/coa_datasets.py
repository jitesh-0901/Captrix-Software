"""
Inbuilt Multi-Industry Indian Chart of Accounts & Schedule III Training Dataset.
Covers:
- Manufacturing & Engineering
- IT / SaaS / Technology Startups
- Retail, Wholesale & E-Commerce
- Construction, Infrastructure & Real Estate
- Healthcare & Pharma
- NBFC / Financial Services
- Ind AS (116 Leases, 115 Contracts, 109 Financial Instruments, 102 Share-Based Payments)
"""

from apps.accounting.models import ScheduleIIIGroup


INDUSTRY_COA_TRAINING_DATASET = {
    # --- IT / SaaS / Tech ---
    "saas subscription revenue": ScheduleIIIGroup.REVENUE_OPERATIONS,
    "annual recurring revenue (arr)": ScheduleIIIGroup.REVENUE_OPERATIONS,
    "cloud infrastructure - aws": ScheduleIIIGroup.OTHER_EXPENSES,
    "cloud infrastructure - gcp": ScheduleIIIGroup.OTHER_EXPENSES,
    "cloud infrastructure - azure": ScheduleIIIGroup.OTHER_EXPENSES,
    "payment gateway charges": ScheduleIIIGroup.OTHER_EXPENSES,
    "ssl & domain renewal": ScheduleIIIGroup.OTHER_EXPENSES,
    "esop compensation expense": ScheduleIIIGroup.EMPLOYEE_BENEFITS,
    "esop reserve": ScheduleIIIGroup.RESERVES_SURPLUS,
    "share based payment reserve": ScheduleIIIGroup.RESERVES_SURPLUS,
    "internally developed software": ScheduleIIIGroup.INTANGIBLE,
    "capitalized software development": ScheduleIIIGroup.INTANGIBLE,
    "unbilled revenue - it services": ScheduleIIIGroup.TRADE_RECEIVABLES,
    "deferred revenue - annual plans": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,

    # --- Manufacturing & Engineering ---
    "raw material consumed - steel": ScheduleIIIGroup.COST_OF_MATERIALS,
    "raw material consumed - aluminum": ScheduleIIIGroup.COST_OF_MATERIALS,
    "packing material consumed": ScheduleIIIGroup.COST_OF_MATERIALS,
    "stores and spares consumed": ScheduleIIIGroup.COST_OF_MATERIALS,
    "job work charges paid": ScheduleIIIGroup.COST_OF_MATERIALS,
    "factory power & fuel": ScheduleIIIGroup.OTHER_EXPENSES,
    "diesel for dg set": ScheduleIIIGroup.OTHER_EXPENSES,
    "effluent treatment charges": ScheduleIIIGroup.OTHER_EXPENSES,
    "work-in-progress inventory": ScheduleIIIGroup.INVENTORIES,
    "finished goods inventory": ScheduleIIIGroup.INVENTORIES,
    "raw material inventory": ScheduleIIIGroup.INVENTORIES,
    "scrap sales - metal": ScheduleIIIGroup.OTHER_INCOME,
    "duty drawback received": ScheduleIIIGroup.OTHER_INCOME,
    "rodtep export incentive": ScheduleIIIGroup.OTHER_INCOME,
    "capital work in progress - machinery": ScheduleIIIGroup.PPE,
    "capital advances - plant": ScheduleIIIGroup.LONG_TERM_LOANS_ADV,

    # --- Retail, Wholesale & E-Commerce ---
    "marketplace commission - amazon": ScheduleIIIGroup.OTHER_EXPENSES,
    "marketplace commission - flipkart": ScheduleIIIGroup.OTHER_EXPENSES,
    "cod collection charges": ScheduleIIIGroup.OTHER_EXPENSES,
    "last mile delivery charges": ScheduleIIIGroup.OTHER_EXPENSES,
    "stock in trade - retail": ScheduleIIIGroup.INVENTORIES,
    "tcs receivable - ecommerce": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "gift voucher liability": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "customer loyalty points provision": ScheduleIIIGroup.SHORT_TERM_PROVISIONS,

    # --- Construction, Infrastructure & Real Estate ---
    "cement & steel consumption": ScheduleIIIGroup.COST_OF_MATERIALS,
    "subcontractor billing": ScheduleIIIGroup.OTHER_EXPENSES,
    "earnest money deposit (emd)": ScheduleIIIGroup.LONG_TERM_LOANS_ADV,
    "retention money receivable": ScheduleIIIGroup.TRADE_RECEIVABLES,
    "retention money payable": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "mobilisation advance from client": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "mobilisation advance to contractor": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "contract assets - wip": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "contract liabilities - advances": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,

    # --- Healthcare & Pharma ---
    "clinical trial expenses": ScheduleIIIGroup.OTHER_EXPENSES,
    "r&d laboratory consumables": ScheduleIIIGroup.COST_OF_MATERIALS,
    "medical equipment - diagnostic": ScheduleIIIGroup.PPE,
    "pharma formulation patents": ScheduleIIIGroup.INTANGIBLE,
    "hospital inpatient revenue": ScheduleIIIGroup.REVENUE_OPERATIONS,
    "pharmacy sales": ScheduleIIIGroup.REVENUE_OPERATIONS,

    # --- NBFC / Financial Services ---
    "interest income on loans": ScheduleIIIGroup.REVENUE_OPERATIONS,
    "processing fee income": ScheduleIIIGroup.REVENUE_OPERATIONS,
    "impairment on financial instruments": ScheduleIIIGroup.OTHER_EXPENSES,
    "provision for standard assets": ScheduleIIIGroup.SHORT_TERM_PROVISIONS,
    "statutory reserve u/s 45-ic": ScheduleIIIGroup.RESERVES_SURPLUS,
    "non-convertible debentures (ncd)": ScheduleIIIGroup.LONG_TERM_BORROWINGS,

    # --- Ind AS & Statutory Compliance Ledgers ---
    "right of use asset - office": ScheduleIIIGroup.PPE,
    "right of use asset - warehouse": ScheduleIIIGroup.PPE,
    "lease liability - non current": ScheduleIIIGroup.LONG_TERM_BORROWINGS,
    "lease liability - current": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "interest on lease liability": ScheduleIIIGroup.FINANCE_COSTS,
    "depreciation on rou asset": ScheduleIIIGroup.DEPRECIATION_AMORT,
    "deferred tax asset (net)": ScheduleIIIGroup.DEFERRED_TAX_ASSET,
    "deferred tax liability (net)": ScheduleIIIGroup.DEFERRED_TAX_LIABILITY,
    "mat credit entitlement": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "csr expenditure u/s 135": ScheduleIIIGroup.OTHER_EXPENSES,
    "unspent csr liability": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "provision for gratuity - non current": ScheduleIIIGroup.LONG_TERM_PROVISIONS,
    "provision for leave encashment - current": ScheduleIIIGroup.SHORT_TERM_PROVISIONS,
    "msme interest u/s 23": ScheduleIIIGroup.FINANCE_COSTS,
    "rcm output cgst payable": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "rcm output sgst payable": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "rcm input igst credit": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "ineligible itc written off": ScheduleIIIGroup.OTHER_EXPENSES,
    "tds payable - 194c": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "tds payable - 194j": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "tds payable - 194i": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "tds payable - 192": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    "tds receivable - fy 2024-25": ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    "unclaimed dividend": ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
}
