import re
import math
from functools import lru_cache
from decimal import Decimal
from datetime import datetime, date
from collections import defaultdict
from .models import TrialBalanceSnapshot, Transaction, LedgerAccount, ChartOfAccounts, ScheduleIIIGroup, AccountType, VoucherType
from .coa_datasets import INDUSTRY_COA_TRAINING_DATASET
from apps.ingestion.parsers import parse_indian_amount

_VALID_SCHEDULE_III_GROUPS = frozenset(ScheduleIIIGroup.values)

def _compile_substrings(*terms: str) -> re.Pattern:
    return re.compile('|'.join(re.escape(t) for t in terms))

_NAME_PUNCT_TRANS = str.maketrans({'-': ' ', '/': ' ', '&': ' ', '(': ' ', ')': ' ', '.': ' '})
_PAYABLE_TERM_RX = _compile_substrings('payable', 'due', 'accrued', 'outstanding', 'liability', 'deduction')
_ADVANCE_TERM_RX = _compile_substrings('advance', 'prepaid', 'deposit', 'receivable')

# Precompiled patterns & sets for classify_schedule_iii (exact preservation of precedence and keywords)
_S0_CONTRA_DEPR_RX = _compile_substrings('accumulated depreciation', 'provision for depreciation', 'contra asset')
_S0_DEPR_RX = _compile_substrings('depreciation', 'amortization', 'amortisation', 'depreciation & amortization')
_S0_TAX_EXP_RX = _compile_substrings('income tax expense', 'current tax expense', 'corporate tax expense', 'income tax provision expense')
_S0B_FIN_COST_RX = _compile_substrings(
    'interest on loan', 'interest on bank loan', 'interest on term loan', 'interest on borrowing',
    'interest on od', 'interest on cc', 'interest on cash credit', 'interest paid', 'interest expense',
    'bank charges', 'bank fee', 'finance charge', 'finance charges', 'finance costs', 'bank commission',
    'loan processing charges', 'loan processing fee', 'cheque return charges', 'cheque bounce charges',
    'lc charges', 'bank guarantee charges', 'bill discounting charges', 'interest on msme', 'msme interest'
)
_S0B_INT_BORROW_WORDS = frozenset(('loan', 'cc', 'od', 'borrowing', 'term', 'debenture', 'msme'))
_S0B_INT_INC_WORDS = frozenset(('income', 'received', 'accrued', 'receivable'))
_S0B_PROC_BANK_RX = _compile_substrings('bank', 'loan', 'credit', 'finance')
_S0C_COGS_RX = _compile_substrings(
    'cost of materials', 'cost of material', 'cost of goods sold', 'cogs',
    'raw material purchase', 'raw materials purchase', 'raw material consumed',
    'trading purchase', 'purchase of stock-in-trade', 'purchases - trading',
    'freight inward', 'carriage inward', 'cartage inward', 'transport inward',
    'customs duty', 'import duty', 'clearing & forwarding inward', 'octroi inward',
    'loading and unloading', 'hamali', 'coolie & cartage', 'direct expenses',
    'manufacturing expenses', 'factory wages', 'factory rent', 'factory power', 'power & fuel',
    'job work charges paid', 'processing charges'
)
_S0C_NOT_ASSET_WORDS = frozenset(('asset', 'fixed', 'equipment'))
_S0C_GOODS_WORDS = frozenset(('goods', 'trading', 'material', 'materials', 'stock'))
_S0C_OUTWARD_RX = _compile_substrings('outward', 'delivery', 'sales')

_S1_EXP_WORDS = frozenset(('expense', 'charge', 'cost', 'paid'))
_S1_EXP_WORDS_B = frozenset(('expense', 'cost', 'charge'))
_S1A_LT_PROV_RX = _compile_substrings('long term gratuity', 'long-term gratuity', 'provision for gratuity', 'gratuity provision (long term)')
_S1B_ST_PROV_RX = _compile_substrings(
    'provision for tax', 'tax provision', 'provision for income tax', 'current tax provision',
    'provision for bonus', 'provision for leave encashment', 'provision for expenses',
    'provision for warranties', 'provision for doubtful debts', 'provision for bad debts',
    'provision for expected credit loss', 'ecl provision'
)
_S1C_TRADE_PAY_RX = _compile_substrings(
    'sundry creditor', 'sundry creditors', 'trade creditor', 'trade creditors',
    'trade payable', 'trade payables', 'accounts payable', 'vendor payable',
    'suppliers payable', 'creditor for goods', 'creditor for supplies', 'creditor for purchase',
    'msme creditor', 'msme payable', 'micro enterprise', 'small enterprise', 'bills payable', 'acceptances',
    'supplier', 'suppliers', 'vendor', 'vendors', 'creditor', 'creditors'
)
_S1C_ADV_VENDOR_RX = _compile_substrings('advance to', 'advance against', 'prepaid')
_S1D_PF_RX = _compile_substrings('provident fund', 'pf', 'epf')
_S1D_ESI_RX = _compile_substrings('esi', 'esic')
_S1D_PT_RX = _compile_substrings('professional tax', ' pt ')
_S1D_LWF_RX = _compile_substrings('labour welfare fund', ' lwf ')
_S1D_TDS_RX = _compile_substrings('tds', 'tcs', 'withholding tax')
_S1D_GST_OUT_RX = _compile_substrings('gst payable', 'output gst', 'output cgst', 'output sgst', 'output igst', 'output utgst', 'rcm payable', 'reverse charge payable')
_S1D_PAYABLE_SUB_RX = _compile_substrings(
    'salary', 'salaries', 'wages', 'bonus', 'incentive', 'stipend', 'gratuity',
    'leave encashment', 'reimbursement', 'director remuneration', 'partner salary',
    'audit fee', 'expenses', 'charges', 'rent', 'electricity', 'telephone',
    'subcontractor', 'consulting fee'
)
_S1D_STATUTORY_RX = _compile_substrings('duties & taxes', 'duties and taxes', 'statutory', 'tax deduction')
_S1D_ADV_CUST_RX = _compile_substrings(
    'advance from customer', 'customer advance', 'unearned revenue', 'deferred revenue',
    'advance billing', 'income received in advance', 'retention money payable',
    'security deposit received', 'security deposit payable'
)

_S2_ST_LOANS_RX = _compile_substrings(
    'staff advance', 'advance to staff', 'employee advance', 'staff loan', 'festival advance',
    'salary advance', 'travel advance', 'imprest advance', 'short term advance', 'short term loan given',
    'loan to director', 'loan to employee'
)
_S2_OCA_RX = _compile_substrings(
    'gst input', 'input gst', 'input cgst', 'input sgst', 'input igst', 'input utgst',
    'input tax credit', 'itc', 'gst credit', 'electronic cash ledger', 'gst electronic cash ledger',
    'electronic credit ledger', 'gst electronic credit ledger', 'cash ledger', 'credit ledger',
    'tds receivable', 'tcs receivable', 'advance tax', 'advance income tax', 'income tax paid',
    'advance tax paid', 'self assessment tax', 'income tax refund', 'mat credit',
    'advance to vendor', 'advance to supplier', 'supplier advance', 'vendor advance',
    'advance against purchase', 'accrued interest', 'interest accrued'
)
_S2_PREPAID_RX = _compile_substrings('prepaid expense', 'prepaid expenses', 'prepaid insurance', 'prepaid rent', 'prepaid software', 'prepaid amc')

_S3_ST_BORROW_RX = _compile_substrings(
    'cash credit', 'cc limit', 'cc a/c', 'cc account', 'bank od', 'bank overdraft', 'od limit',
    'overdraft', 'working capital loan', 'working capital facility',
    'short term loan', 'short-term loan', 'short term borrowing', 'short-term borrowing',
    'short term borrowings', 'short-term borrowings', 'packing credit', 'buyer credit', 'bill discounting',
    'unsecured loan', 'loan from director', 'loan from directors', 'loan from partner',
    'loan from partners', 'directors loan', 'partners loan', 'loan from promoter',
    'inter-corporate deposit', 'icd'
)
_S3_LT_BORROW_RX = _compile_substrings(
    'term loan', 'bank term loan', 'housing loan', 'vehicle loan', 'car loan', 'equipment loan',
    'machinery loan', 'project loan', 'mortgage loan', 'debenture', 'debentures', 'bonds',
    'long term loan', 'long term borrowing', 'borrowing', 'secured loan',
    'external commercial borrowing', 'ecb',
    'non-current lease liability', 'non current lease liability', 'lease liability - non current',
    'lease liability (non-current)', 'long term lease liability', 'long-term lease liability'
)

_S4_SHARE_CAP_RX = _compile_substrings(
    'share capital', 'equity capital', 'equity share', 'preference share', 'promoter capital',
    'proprietor capital', "proprietor's capital", 'partner capital', "partner's capital",
    'partners capital', 'owner capital', 'paid up capital', 'called up capital', 'capital a/c',
    'capital account', 'founders capital', 'equity'
)
_S4_NOT_SHARE_CAP_RX = _compile_substrings(
    'working capital', 'capital work', 'gain', 'reserve', 'redemption', 'subsidy',
    'employed', 'expenditure', 'capitalized', 'capitalised', 'advance'
)
_S4_DIV_INC_RX = _compile_substrings('dividend income', 'dividend received')
_S4_DIV_PAY_RX = _compile_substrings('dividend payable', 'unpaid dividend', 'unclaimed dividend')
_S4_RESERVE_RX = _compile_substrings(
    'reserve', 'surplus', 'retained earning', 'retained earnings', 'profit and loss', 'p&l',
    'general reserve', 'securities premium', 'share premium', 'statutory reserve',
    'special reserve', 'debenture redemption reserve', 'revaluation reserve',
    'drawings', "proprietor's drawings", 'proprietor drawings', 'partner drawings',
    'partners drawings', 'interim dividend', 'proposed dividend', 'dividend paid'
)
_S4_DIV_EXCL_WORDS = frozenset(('income', 'received', 'yield', 'payable', 'unpaid', 'unclaimed'))

_S5A_INTANG_RX = _compile_substrings(
    'software license', 'software asset', 'computer software', 'erp software',
    'erp implementation', 'patent', 'patents', 'trademark', 'trademarks', 'brand',
    'copyright', 'copyrights', 'goodwill', 'intellectual property', 'ip rights',
    'domain name', 'website development cost', 'intangible asset', 'intangible'
)
_S5A_NOT_INTANG_RX = _compile_substrings('subscription', 'saas', 'amc', 'maintenance', 'monthly', 'annual fee')
_S5B_INVEST_RX = _compile_substrings(
    'investment', 'investments', 'investment in subsidiary', 'shares', 'equity shares',
    'preference shares', 'mutual fund', 'mutual funds', 'bonds investment', 'government securities',
    'g-sec', 'national savings certificate', 'nsc', 'fixed deposit (non-current)', 'long term fd'
)
_S5B_NOT_INVEST_WORDS = frozenset(('income', 'gain', 'interest', 'dividend'))
_S5C_LT_LOANS_RX = _compile_substrings(
    'security deposit', 'rental deposit', 'office deposit', 'electricity deposit', 'eb deposit',
    'telephone deposit', 'water deposit', 'tender deposit', 'earnest money deposit', 'emd',
    'lease deposit', 'vat deposit', 'sales tax deposit', 'capital advance', 'long-term loan',
    'long term loan', 'long term loans & advances', 'long term advance'
)
_S5D_CLOUD_RX = _compile_substrings(
    'aws', 'amazon web services', 'azure', 'microsoft azure', 'google cloud', 'gcp',
    'digitalocean', 'linode', 'hetzner', 'cloud hosting', 'server hosting', 'web hosting',
    'cloud servers', 'cloud infrastructure', 'mongodb', 'redis', 'datadog', 'sentry',
    'new relic', 'pagerduty', 'cloudflare', 'fastly', 'twilio', 'sendgrid', 'mailchimp',
    'openai', 'chatgpt', 'anthropic', 'claude api', 'gemini api', 'api subscription',
    'github', 'gitlab', 'jira', 'atlassian', 'confluence', 'slack', 'zoom', 'microsoft teams',
    'google workspace', 'g-suite', 'office 365', 'notion', 'figma', 'trello', 'asana',
    'adobe creative cloud', 'razorpay', 'stripe', 'cashfree', 'payment gateway',
    'domain renewal', 'ssl certificate', 'ssl certificates', 'domain registration'
)
_S5D_DOM_WORDS = frozenset(('domain', 'ssl', 'dns'))
_S5D_DOM_EXCL_RX = _compile_substrings('asset', 'income', 'revenue')
_S5D_REV_WORDS = frozenset(('income', 'revenue', 'receipts', 'billing', 'sales'))
_S5D_CAP_RX = _compile_substrings('asset', 'capitalized', 'capitalised', 'gross block')

_S5E_VEH_WORDS = frozenset(('car', 'cars', 'vehicle', 'vehicles', 'bike', 'truck', 'van'))
_S5E_VEH_RX = _compile_substrings('motor car', 'delivery van', 'two wheeler')
_S5E_PPE_EXACT = frozenset(('asset', 'fixed asset', 'gross block'))
_S5E_PPE_RX = _compile_substrings(
    'plant', 'machinery', 'computer', 'computers', 'laptop', 'laptops', 'desktop', 'macbook',
    'networking equipment', 'router', 'switch', 'firewall', 'ups', 'printer', 'scanner',
    'office equipment', 'furniture', 'fixture', 'furnitures & fixtures', 'interior decoration',
    'air conditioner', 'ac plant', 'cctv', 'building', 'office building', 'factory building',
    'land', 'freehold land', 'leasehold land', 'gross block', 'fixed asset',
    'capital work in progress', 'cwip', 'right of use asset', 'right-of-use asset', 'rou asset'
)
_S5E_CLOUD_HOST_RX = _compile_substrings('cloud', 'azure', 'aws', 'gcp', 'hosting')
_S5E_HW_EXCL_RX = _compile_substrings('purchase', 'trading', 'sale', 'sales')

_S6_INV_RX = _compile_substrings(
    'inventory', 'inventories', 'stock', 'stock in hand', 'closing stock', 'opening stock',
    'raw material', 'raw materials', 'work in progress', 'wip', 'semi-finished goods', 'finished goods',
    'stock in trade', 'traded goods', 'stores & spares', 'packing material', 'packing materials', 'consumables'
)
_S6_INV_EXCL_WORDS = frozenset(('purchase', 'purchases', 'consumed', 'consumption', 'sale', 'sales', 'expense', 'expenses', 'cost', 'costs', 'charge', 'charges'))
_S6_REC_RX = _compile_substrings(
    'sundry debtor', 'sundry debtors', 'trade debtor', 'trade debtors', 'debtor',
    'customer', 'client', 'bills receivable', 'trade receivable', 'trade receivables',
    'accounts receivable', 'customer receivable', 'clients receivable', 'unbilled revenue', 'contract asset'
)
_S6_REC_EXCL_RX = _compile_substrings('advance from', 'unearned', 'deferred', 'payable')
_S6_CASH_RX = _compile_substrings('cash in hand', 'petty cash', 'imprest cash', 'cash balance', 'cash account', 'cash a/c')
_S6_CASH_EXCL_RX = _compile_substrings('discount', 'ledger', 'flow', 'credit')
_S6_BANK_RX = _compile_substrings(
    'bank account', 'bank balance', 'bank a/c', 'current account', 'savings account',
    'sweep deposit', 'flexi deposit', 'short term fd', 'fixed deposit with bank',
    'state bank', 'punjab national bank', 'bank of baroda', 'union bank', 'federal bank', 'standard chartered', 'bandhan bank'
)
_S6_BANK_WORDS = frozenset((
    'bank', 'hdfc', 'icici', 'sbi', 'axis', 'kotak', 'pnb', 'canara', 'bob', 'indusind',
    'idbi', 'citibank', 'hsbc', 'dbs', 'rbl'
))
_S6_BANK_BORR_WORDS = frozenset(('interest', 'charges', 'fee', 'loan', 'od', 'overdraft', 'cc'))
_S6_BANK_BORR_RX = _compile_substrings('bank charges', 'bank fee', 'term loan', 'cash credit', 'bank od', 'od limit', 'cc limit', 'cc a/c', 'cc account')

_S7_REV_RX = _compile_substrings(
    'revenue from operations', 'revenue from operation', 'operating revenue', 'operational revenue', 'operating income',
    'software development', 'software export', 'export of services', 'export software',
    'saas revenue', 'subscription revenue', 'api revenue', 'api usage', 'platform fee',
    'cloud consulting', 'consulting income', 'consultancy income', 'implementation revenue',
    'it services', 'it enabled services', 'ites revenue', 'tech support revenue',
    'annual maintenance contract', 'amc revenue', 'license fee received', 'web development', 'app development',
    'sales', 'turnover', 'gross sales', 'domestic sales', 'export sales', 'trading sales',
    'manufacturing sales', 'service income', 'professional fee received', 'job work income',
    'job work receipts', 'gross receipts', 'contract receipts', 'brokerage received', 'commission income'
)
_S7_EXP_WORDS = frozenset(('purchase', 'expense', 'expenses', 'cost', 'payable', 'paid'))
_S7_REV_WORD_EXCL = frozenset(('purchase', 'expense', 'expenses', 'cost', 'payable', 'paid', 'unearned', 'deferred', 'advance'))
_S7_CONSULT_INC_WORDS = frozenset(('revenue', 'income', 'fee', 'receipts', 'billing'))
_S7_OTHER_INC_RX = _compile_substrings(
    'interest income', 'interest received', 'interest on fd', 'interest on fixed deposit',
    'interest on savings', 'interest on income tax refund', 'dividend', 'dividend income',
    'discount received', 'cash discount received', 'scrap sales', 'sale of scrap',
    'profit on sale', 'profit on sale of asset', 'profit on sale of investments', 'forex gain',
    'exchange fluctuation gain', 'foreign exchange gain', 'round off', 'rounding off',
    'miscellaneous income', 'bad debt recovered', 'other income'
)

_S8_EXT_CONS_RX = _compile_substrings('freelance', 'subcontractor', 'consultant fee', 'consultancy fee', 'audit fee', 'director fee', 'professional fee')
_S8_EMP_RX = _compile_substrings(
    'basic salary', 'house rent allowance', 'dearness allowance', 'da allowance',
    'special allowance', 'medical allowance', 'conveyance allowance', 'leave travel allowance',
    'uniform allowance', 'shift allowance', 'night shift allowance', 'overtime',
    'overtime allowance', 'on-call allowance', 'variable pay', 'incentive', 'incentives',
    'performance bonus', 'leave encashment', 'notice pay buyout', 'intern stipend', 'stipend',
    'work from home', 'broadband reimbursement', 'internet reimbursement',
    'mobile reimbursement', 'fuel reimbursement', 'food coupons', 'sodexo', 'zeta',
    'meal allowance', 'staff welfare', 'employee welfare', 'pantry', 'office snacks',
    'tea & coffee', 'tea expenses', 'team lunch', 'team outing', 'employee engagement',
    'festival celebration', 'gift to staff', 'swag kit', 'training & certifications',
    'group health insurance', 'group term insurance', 'group term life', 'group mediclaim',
    'mediclaim premium', 'staff insurance', 'employee insurance', 'pf contribution',
    'employer pf', 'epf contribution', 'eps contribution', 'edli contribution',
    'pf admin charges', 'esi contribution', 'employer esi', 'esic contribution',
    'labour welfare fund', 'lwf contribution', 'gratuity expense', 'gratuity provision expense',
    'gratuity paid', 'staff training', 'employee cost', 'employee costs', 'staff cost', 'staff costs',
    'employee benefit', 'employee benefits', 'employee expense', 'employee expenses', 'staff expense', 'staff expenses',
    'manpower cost', 'manpower expenses', 'personnel expenses', 'personnel cost', 'payroll'
)
_S8_GRAT_EXP_RX = _compile_substrings('expense', 'charge', 'cost', 'paid', 'provision')

_S9_OTHER_EXP_RX = _compile_substrings(
    'sub-contractor', 'subcontractor', 'freelance', 'tech consultancy', 'ui/ux',
    'qa charges', 'testing charges', 'devops consulting', 'penetration testing',
    'security audit', 'vulnerability assessment', 'soc 2 audit', 'iso certification',
    'audit fee', 'tax audit', 'statutory audit', 'internal audit', 'legal fee',
    'legal & professional', 'legal expenses', 'advocate fee', 'professional charges',
    'professional fees', 'consultancy charges', 'roc filing fee', 'secretarial fees',
    'office rent', 'shop rent', 'godown rent', 'warehouse rent', 'electricity',
    'power charges', 'power & utilities', 'power and utilities', 'utilities', 'power',
    'water', 'water can', 'printing', 'stationery', 'postage',
    'courier', 'telephone', 'mobile', 'internet', 'communication', 'travelling',
    'travel', 'business travel', 'hotel accommodation', 'flight tickets', 'cab charges',
    'conveyance', 'fuel', 'petrol', 'diesel', 'vehicle maintenance', 'vehicle repair',
    'office maintenance', 'repair', 'repairs & maintenance', 'renovation', 'cleaning & sanitation',
    'security service', 'security guard', 'sweeping charges', 'xerox & photocopy',
    'pooja expenses', 'temple expenses',
    'advertisement', 'marketing', 'digital marketing', 'google ads', 'facebook ads',
    'seo services', 'promotional expenses', 'publicity', 'business promotion',
    'exhibition expenses', 'commission paid', 'brokerage', 'discount allowed',
    'trade discount', 'bad debts', 'sundry balances written off', 'property tax',
    'trade license fee', 'gst late fee', 'gst interest', 'insurance', 'office expenses',
    'general expenses', 'miscellaneous expenses', 'freight outward', 'carriage outward',
    'cartage outward', 'delivery charges', 'csr expenditure', 'csr expense', 'corporate social responsibility'
)
_S9_GEN_EXP_WORDS = frozenset(('expense', 'expenses', 'charges', 'fee', 'fees', 'cost', 'costs', 'loss', 'maintenance', 'rent'))
_S9_GEN_INC_WORDS = frozenset(('income', 'receipt', 'receipts', 'gain', 'discount received'))
_S9_GEN_PAY_WORDS = frozenset(('payable', 'due', 'liability', 'liabilities'))
_S9_GEN_REC_WORDS = frozenset(('receivable', 'advance', 'deposit', 'refund', 'prepaid', 'assets'))

_EXACT_SCHEDULE_III_MAP = {
    'other current assets': ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
    'other current liabilities': ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
    'short-term borrowings': ScheduleIIIGroup.SHORT_TERM_BORROWINGS,
    'short term borrowings': ScheduleIIIGroup.SHORT_TERM_BORROWINGS,
    'long-term borrowings': ScheduleIIIGroup.LONG_TERM_BORROWINGS,
    'long term borrowings': ScheduleIIIGroup.LONG_TERM_BORROWINGS,
    'short-term provisions': ScheduleIIIGroup.SHORT_TERM_PROVISIONS,
    'long-term provisions': ScheduleIIIGroup.LONG_TERM_PROVISIONS,
    'short-term loans and advances': ScheduleIIIGroup.SHORT_TERM_LOANS,
    'long-term loans and advances': ScheduleIIIGroup.LONG_TERM_LOANS_ADV,
    'deferred tax assets': ScheduleIIIGroup.DEFERRED_TAX_ASSET,
    'deferred tax asset': ScheduleIIIGroup.DEFERRED_TAX_ASSET,
    'deferred tax liabilities': ScheduleIIIGroup.DEFERRED_TAX_LIABILITY,
    'deferred tax liability': ScheduleIIIGroup.DEFERRED_TAX_LIABILITY,
    'non-current investments': ScheduleIIIGroup.NON_CURRENT_INVESTMENTS,
    'intangible assets': ScheduleIIIGroup.INTANGIBLE,
    'reserves and surplus': ScheduleIIIGroup.RESERVES_SURPLUS,
    **INDUSTRY_COA_TRAINING_DATASET,
}

_GROUP_TO_ACCOUNT_TYPE = {
    ScheduleIIIGroup.PPE: AccountType.ASSET,
    ScheduleIIIGroup.INTANGIBLE: AccountType.ASSET,
    ScheduleIIIGroup.NON_CURRENT_INVESTMENTS: AccountType.ASSET,
    ScheduleIIIGroup.DEFERRED_TAX_ASSET: AccountType.ASSET,
    ScheduleIIIGroup.TRADE_RECEIVABLES: AccountType.ASSET,
    ScheduleIIIGroup.CASH_EQUIVALENTS: AccountType.ASSET,
    ScheduleIIIGroup.INVENTORIES: AccountType.ASSET,
    ScheduleIIIGroup.SHORT_TERM_LOANS: AccountType.ASSET,
    ScheduleIIIGroup.LONG_TERM_LOANS_ADV: AccountType.ASSET,
    ScheduleIIIGroup.OTHER_CURRENT_ASSETS: AccountType.ASSET,
    ScheduleIIIGroup.SHARE_CAPITAL: AccountType.EQUITY,
    ScheduleIIIGroup.RESERVES_SURPLUS: AccountType.EQUITY,
    ScheduleIIIGroup.LONG_TERM_BORROWINGS: AccountType.LIABILITY,
    ScheduleIIIGroup.TRADE_PAYABLES: AccountType.LIABILITY,
    ScheduleIIIGroup.DEFERRED_TAX_LIABILITY: AccountType.LIABILITY,
    ScheduleIIIGroup.LONG_TERM_PROVISIONS: AccountType.LIABILITY,
    ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES: AccountType.LIABILITY,
    ScheduleIIIGroup.SHORT_TERM_PROVISIONS: AccountType.LIABILITY,
    ScheduleIIIGroup.SHORT_TERM_BORROWINGS: AccountType.LIABILITY,
    ScheduleIIIGroup.REVENUE_OPERATIONS: AccountType.REVENUE,
    ScheduleIIIGroup.OTHER_INCOME: AccountType.REVENUE,
}

BENFORD_EXPECTED = {
    1: 0.301,
    2: 0.176,
    3: 0.125,
    4: 0.097,
    5: 0.079,
    6: 0.067,
    7: 0.058,
    8: 0.051,
    9: 0.046
}

@lru_cache(maxsize=131072)
def classify_schedule_iii(account_name: str) -> str:
    """
    Deterministically maps Indian ledger account names to Schedule III Division I & II groupings.
    Supports all business scales: small proprietorships, partnerships, MSMEs, IT/tech startups,
    and large corporations, resolving every micro employee, cloud, SaaS, and subledger account.
    """
    if not account_name:
        return ScheduleIIIGroup.OTHER_EXPENSES
    name = str(account_name).lower().strip()
    if name.startswith('head ') or name.startswith('account item ') or name.startswith('test account '):
        return ScheduleIIIGroup.OTHER_EXPENSES
    exact_grp = _EXACT_SCHEDULE_III_MAP.get(name)
    if exact_grp is not None:
        return exact_grp
    if 'deferred tax asset' in name or name in ('dta', 'dta (net)'):
        return ScheduleIIIGroup.DEFERRED_TAX_ASSET
    if 'deferred tax liabilit' in name or name in ('dtl', 'dtl (net)'):
        return ScheduleIIIGroup.DEFERRED_TAX_LIABILITY

    # STEP 0: DEPRECIATION AND AMORTIZATION (P&L EXPENSE)
    if _S0_CONTRA_DEPR_RX.search(name) is not None:
        return ScheduleIIIGroup.PPE
    if _S0_DEPR_RX.search(name) is not None:
        return ScheduleIIIGroup.DEPRECIATION_AMORT
    if _S0_TAX_EXP_RX.search(name) is not None:
        return ScheduleIIIGroup.TAX_EXPENSE

    words = set(name.translate(_NAME_PUNCT_TRANS).split())
    has_payable_term = _PAYABLE_TERM_RX.search(name) is not None
    has_advance_term = _ADVANCE_TERM_RX.search(name) is not None

    # STEP 0B: FINANCE COSTS & INTEREST EXPENSES (P&L EXPENSE)
    if (
        _S0B_FIN_COST_RX.search(name) is not None
        or ('interest' in words and not words.isdisjoint(_S0B_INT_BORROW_WORDS) and words.isdisjoint(_S0B_INT_INC_WORDS))
        or ('processing fee' in name and _S0B_PROC_BANK_RX.search(name) is not None)
    ):
        return ScheduleIIIGroup.FINANCE_COSTS

    # STEP 0C: DIRECT MANUFACTURING / PURCHASES / INWARD FREIGHT & CARTAGE
    if (
        _S0C_COGS_RX.search(name) is not None
        or ('purchases' in words and words.isdisjoint(_S0C_NOT_ASSET_WORDS))
        or ('purchase' in words and not words.isdisjoint(_S0C_GOODS_WORDS))
        or ('cartage' in words and _S0C_OUTWARD_RX.search(name) is None)
    ):
        return ScheduleIIIGroup.COST_OF_MATERIALS

    # Ind AS 116 Non-Current Lease Liability (must precede generic payable/rent substring checks)
    if 'lease liability' in name and any(k in name for k in ('non-current', 'non current', 'long term', 'long-term')):
        return ScheduleIIIGroup.LONG_TERM_BORROWINGS

    # STEP 1: SPECIFIC STATUTORY & OPERATING LIABILITIES (PAYABLES & PROVISIONS)
    if _S1A_LT_PROV_RX.search(name) is not None and not has_advance_term and words.isdisjoint(_S1_EXP_WORDS):
        return ScheduleIIIGroup.LONG_TERM_PROVISIONS

    if _S1B_ST_PROV_RX.search(name) is not None and not has_advance_term and words.isdisjoint(_S1_EXP_WORDS_B):
        return ScheduleIIIGroup.SHORT_TERM_PROVISIONS

    if _S1C_TRADE_PAY_RX.search(name) is not None and _S1C_ADV_VENDOR_RX.search(name) is None:
        return ScheduleIIIGroup.TRADE_PAYABLES

    if _S1D_GST_OUT_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES

    if has_payable_term:
        if (
            _S1D_PF_RX.search(name) is not None
            or _S1D_ESI_RX.search(name) is not None
            or _S1D_PT_RX.search(name) is not None or name.startswith('pt ') or name.endswith(' pt') or '(pt)' in name or 'pt payable' in name
            or _S1D_LWF_RX.search(name) is not None or name.startswith('lwf ') or name.endswith(' lwf') or '(lwf)' in name or 'lwf payable' in name
            or _S1D_TDS_RX.search(name) is not None
            or _S1D_PAYABLE_SUB_RX.search(name) is not None
            or _S1D_STATUTORY_RX.search(name) is not None
        ):
            return ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES

    if _S1D_ADV_CUST_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES

    # STEP 2: ADVANCES, PREPAIDS & SHORT-TERM LOANS (ASSETS)
    if _S2_ST_LOANS_RX.search(name) is not None:
        return ScheduleIIIGroup.SHORT_TERM_LOANS

    if _S2_OCA_RX.search(name) is not None or ('advance' in words and 'tax' in words):
        return ScheduleIIIGroup.OTHER_CURRENT_ASSETS

    if _S2_PREPAID_RX.search(name) is not None or ('prepaid' in words and not has_payable_term):
        return ScheduleIIIGroup.OTHER_CURRENT_ASSETS

    # STEP 3: BORROWINGS (SHORT-TERM VS LONG-TERM)
    if _S3_ST_BORROW_RX.search(name) is not None:
        return ScheduleIIIGroup.SHORT_TERM_BORROWINGS

    if _S3_LT_BORROW_RX.search(name) is not None:
        return ScheduleIIIGroup.LONG_TERM_BORROWINGS

    # STEP 4: EQUITY & RESERVES
    if 'capital reserve' in name or 'capital redemption reserve' in name:
        return ScheduleIIIGroup.RESERVES_SURPLUS

    if _S4_SHARE_CAP_RX.search(name) is not None:
        return ScheduleIIIGroup.SHARE_CAPITAL

    if 'capital' in words and _S4_NOT_SHARE_CAP_RX.search(name) is None:
        return ScheduleIIIGroup.SHARE_CAPITAL

    if _S4_DIV_INC_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_INCOME

    if _S4_DIV_PAY_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES

    if _S4_RESERVE_RX.search(name) is not None or ('dividend' in words and words.isdisjoint(_S4_DIV_EXCL_WORDS)):
        return ScheduleIIIGroup.RESERVES_SURPLUS

    # STEP 5: NON-CURRENT ASSETS (INTANGIBLES, INVESTMENTS, DEPOSITS, PPE)
    if _S5A_INTANG_RX.search(name) is not None and _S5A_NOT_INTANG_RX.search(name) is None:
        return ScheduleIIIGroup.INTANGIBLE

    if _S5B_INVEST_RX.search(name) is not None and words.isdisjoint(_S5B_NOT_INVEST_WORDS):
        return ScheduleIIIGroup.NON_CURRENT_INVESTMENTS

    if _S5C_LT_LOANS_RX.search(name) is not None:
        return ScheduleIIIGroup.LONG_TERM_LOANS_ADV

    is_cloud_tool = _S5D_CLOUD_RX.search(name) is not None or (
        not words.isdisjoint(_S5D_DOM_WORDS) and _S5D_DOM_EXCL_RX.search(name) is None
    )
    if is_cloud_tool and words.isdisjoint(_S5D_REV_WORDS) and _S5D_CAP_RX.search(name) is None:
        return ScheduleIIIGroup.OTHER_EXPENSES

    is_vehicle = (not words.isdisjoint(_S5E_VEH_WORDS)) or _S5E_VEH_RX.search(name) is not None
    is_monitor = ('monitor' in words or 'monitors' in words) and 'monitoring' not in name
    if (
        name in _S5E_PPE_EXACT
        or _S5E_PPE_RX.search(name) is not None
        or (('server' in words or 'servers' in words) and _S5E_CLOUD_HOST_RX.search(name) is None)
        or is_vehicle
        or is_monitor
        or ('hardware' in words and _S5E_HW_EXCL_RX.search(name) is None)
    ):
        return ScheduleIIIGroup.PPE

    # STEP 6: CURRENT ASSETS (INVENTORIES, TRADE RECEIVABLES, CASH & BANK)
    if _S6_INV_RX.search(name) is not None and words.isdisjoint(_S6_INV_EXCL_WORDS):
        return ScheduleIIIGroup.INVENTORIES

    if _S6_REC_RX.search(name) is not None and _S6_REC_EXCL_RX.search(name) is None:
        return ScheduleIIIGroup.TRADE_RECEIVABLES

    is_cash = _S6_CASH_RX.search(name) is not None or (
        'cash' in words and 'encashment' not in name and _S6_CASH_EXCL_RX.search(name) is None
    )
    if is_cash or _S6_BANK_RX.search(name) is not None or (not words.isdisjoint(_S6_BANK_WORDS)):
        if words.isdisjoint(_S6_BANK_BORR_WORDS) and _S6_BANK_BORR_RX.search(name) is None:
            return ScheduleIIIGroup.CASH_EQUIVALENTS

    # STEP 7: REVENUE FROM OPERATIONS & OTHER INCOME
    if _S7_REV_RX.search(name) is not None and words.isdisjoint(_S7_EXP_WORDS):
        return ScheduleIIIGroup.REVENUE_OPERATIONS

    if 'revenue' in words and words.isdisjoint(_S7_REV_WORD_EXCL):
        return ScheduleIIIGroup.REVENUE_OPERATIONS

    if ('consulting' in name or 'consultancy' in name) and not words.isdisjoint(_S7_CONSULT_INC_WORDS):
        return ScheduleIIIGroup.REVENUE_OPERATIONS

    if _S7_OTHER_INC_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_INCOME

    # STEP 8: EMPLOYEE BENEFITS EXPENSE
    if _S8_EXT_CONS_RX.search(name) is None:
        if (
            _S8_EMP_RX.search(name) is not None
            or (('lta' in words or 'hra' in words or 'wfh' in words) and not has_payable_term)
            or (('salary' in words or 'salaries' in words or 'wages' in words or 'remuneration' in words) and not has_payable_term)
            or ('bonus' in words and not has_payable_term and 'provision' not in words)
            or ('gratuity' in words and _S8_GRAT_EXP_RX.search(name) is not None and not has_payable_term and 'liability' not in name)
            or ('provident fund' in name and not has_payable_term)
        ):
            return ScheduleIIIGroup.EMPLOYEE_BENEFITS

    # STEP 9: OTHER EXPENSES
    if _S9_OTHER_EXP_RX.search(name) is not None:
        return ScheduleIIIGroup.OTHER_EXPENSES

    if not words.isdisjoint(_S9_GEN_EXP_WORDS):
        return ScheduleIIIGroup.OTHER_EXPENSES
    elif not words.isdisjoint(_S9_GEN_INC_WORDS):
        return ScheduleIIIGroup.OTHER_INCOME
    elif not words.isdisjoint(_S9_GEN_PAY_WORDS):
        return ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES
    elif not words.isdisjoint(_S9_GEN_REC_WORDS):
        return ScheduleIIIGroup.OTHER_CURRENT_ASSETS

    return ScheduleIIIGroup.UNCLASSIFIED

def get_account_type_for_schedule_group(group: str) -> str:
    return _GROUP_TO_ACCOUNT_TYPE.get(group, AccountType.EXPENSE)


def extract_account_name(row_dict: dict) -> str:
    """
    Deterministically extracts the ledger / account title from a row dict.
    Strictly avoids picking account codes, IDs, types, groups, or numbers as the name.
    """
    CATEGORY_LABELS = {
        'asset', 'assets', 'liability', 'liabilities', 'equity', 'income', 'expense',
        'expenses', 'revenue', 'revenues', 'total', 'totals', 'grand total', 'subtotal'
    }

    # 1. Primary explicit account name keys
    for k in (
        'Account Name', 'account_name', 'account name', 'Account_Name',
        'Ledger Name', 'ledger_name', 'ledger name', 'Ledger_Name',
        'Head of Account', 'head of account', 'Head_Of_Account',
        'Party Name', 'party_name', 'party name', 'Party_Name',
        'Account Description', 'account_description', 'Account_Description'
    ):
        v = row_dict.get(k)
        if v is not None:
            val_str = str(v).strip()
            if val_str and not val_str.isdigit() and val_str.lower() not in CATEGORY_LABELS:
                return val_str

    # 2. Particulars / Ledger generic keys (only if not a pure category label)
    for k in (
        'Particulars', 'particulars', 'Particular', 'particular',
        'Account', 'account',
        'Ledger', 'ledger', 'Head', 'head', 'Party', 'party',
        'A/c Heads', 'a/c heads', 'Description', 'description'
    ):
        v = row_dict.get(k)
        if v is not None:
            val_str = str(v).strip()
            if val_str and not val_str.isdigit() and val_str.lower() not in CATEGORY_LABELS:
                return val_str

    # 3. Fuzzy search for name / ledger keys excluding code/type/group
    EXCLUDE_SUBSTRINGS = ['code', 'id', 'number', 'no', 'type', 'group', 'ref', 'source', 'date', 'debit', 'credit', 'amount', 'balance']
    for k, v in row_dict.items():
        if v and str(v).strip():
            clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
            if any(term in clean_k for term in ['name', 'particular', 'ledger', 'head', 'account', 'party']):
                if not any(ex in clean_k for ex in EXCLUDE_SUBSTRINGS):
                    val_str = str(v).strip()
                    if not re.match(r'^\d+$', val_str) and val_str.lower() not in CATEGORY_LABELS:
                        return val_str

    # 4. Fallback: first non-numeric, non-category cell
    for k, v in row_dict.items():
        if v and str(v).strip():
            clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
            if not any(ex in clean_k for ex in EXCLUDE_SUBSTRINGS):
                val_str = str(v).strip()
                if not re.match(r'^-?\d+(\.\d+)?$', val_str) and val_str.lower() not in CATEGORY_LABELS:
                    return val_str

    return ""

_CODE_KEYS_SET = {'account_code', 'account code', 'code', 'gl_code', 'ledger_code', 'a/c code', 'acc_code'}

def extract_account_code(row_dict: dict, fallback_idx: int = 1) -> str:
    for k in (
        'Account Code', 'account_code', 'account code', 'Code', 'code',
        'GL Code', 'gl_code', 'Ledger Code', 'ledger_code', 'A/c Code', 'a/c code',
        'Acc Code', 'acc_code'
    ):
        v = row_dict.get(k)
        if v is not None:
            val_str = str(v).strip()
            if val_str:
                return val_str

    for k, v in row_dict.items():
        if v and str(v).strip():
            clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
            if clean_k in _CODE_KEYS_SET:
                return str(v).strip()
    return f"{1000 + fallback_idx}"

def extract_debit_credit_amounts(row_dict: dict) -> tuple[Decimal, Decimal]:
    """
    Extracts debit and credit Decimal values from a trial balance row dict.
    Strictly prioritizes Closing balance columns over Opening balance columns.
    """
    dr_val = None
    for k in (
        'Closing Debit (INR)', 'closing_debit_inr', 'Closing Debit', 'closing_debit',
        'Closing Dr', 'closing_dr', 'Closing Balance Dr', 'closing balance dr',
        'Debit', 'debit', 'Debit (INR)', 'debit (inr)',
        'Debit_INR', 'debit_inr', 'Dr. Amt', 'dr. amt', 'Dr', 'dr', 'Dr Amount', 'dr amount'
    ):
        if k in row_dict and row_dict[k] is not None and str(row_dict[k]).strip() != '':
            dr_val = row_dict[k]
            break

    cr_val = None
    for k in (
        'Closing Credit (INR)', 'closing_credit_inr', 'Closing Credit', 'closing_credit',
        'Closing Cr', 'closing_cr', 'Closing Balance Cr', 'closing balance cr',
        'Credit', 'credit', 'Credit (INR)', 'credit (inr)',
        'Credit_INR', 'credit_inr', 'Cr. Amt', 'cr. amt', 'Cr', 'cr', 'Cr Amount', 'cr amount'
    ):
        if k in row_dict and row_dict[k] is not None and str(row_dict[k]).strip() != '':
            cr_val = row_dict[k]
            break

    if dr_val is not None or cr_val is not None:
        dr = parse_indian_amount(dr_val) if dr_val is not None else Decimal('0.00')
        cr = parse_indian_amount(cr_val) if cr_val is not None else Decimal('0.00')
        return dr or Decimal('0.00'), cr or Decimal('0.00')

    CLOSING_DR_KEYS = ['closing_debit_inr', 'closing_debit', 'closing debit', 'closing debit inr', 'closing dr', 'closing balance dr', 'debit closing', 'closing_dr']
    CLOSING_CR_KEYS = ['closing_credit_inr', 'closing_credit', 'closing credit', 'closing credit inr', 'closing cr', 'closing balance cr', 'credit closing', 'closing_cr']

    raw_dr = None
    raw_cr = None

    for k, v in row_dict.items():
        clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
        if any(target == clean_k for target in CLOSING_DR_KEYS):
            raw_dr = v
        elif any(target == clean_k for target in CLOSING_CR_KEYS):
            raw_cr = v

    if raw_dr is None:
        STANDARD_DR_KEYS = ['debit (inr)', 'debit_inr', 'debit', 'dr', 'dr amount', 'debit amount', 'withdrawal', 'period_debit_inr', 'period_debit', 'opening_debit_inr', 'opening_debit']
        for target in STANDARD_DR_KEYS:
            for k, v in row_dict.items():
                clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
                if clean_k == target:
                    raw_dr = v
                    break
            if raw_dr is not None:
                break

    if raw_cr is None:
        STANDARD_CR_KEYS = ['credit (inr)', 'credit_inr', 'credit', 'cr', 'cr amount', 'credit amount', 'deposit', 'period_credit_inr', 'period_credit', 'opening_credit_inr', 'opening_credit']
        for target in STANDARD_CR_KEYS:
            for k, v in row_dict.items():
                clean_k = str(k).lower().replace('.', '').replace('_', ' ').strip()
                if clean_k == target:
                    raw_cr = v
                    break
            if raw_cr is not None:
                break

    parsed_dr = parse_indian_amount(raw_dr)
    dr = parsed_dr if parsed_dr is not None else Decimal('0.00')

    parsed_cr = parse_indian_amount(raw_cr)
    cr = parsed_cr if parsed_cr is not None else Decimal('0.00')

    return dr, cr

class TrialBalanceService:
    @staticmethod
    def calculate_trial_balance(rows: list[dict], as_of_date=None, engagement=None, document=None):
        """
        Calculates trial balance totals and checks debit-credit equality deterministically.
        Persists ChartOfAccounts, LedgerAccount, and TrialBalanceSnapshot if engagement is provided.
        Fails closed with explicit difference if out of balance.
        """
        total_dr = Decimal('0.00')
        total_cr = Decimal('0.00')
        processed_accounts = []
        coa_map = {}
        ledger_map = {}
        tb_groups = defaultdict(lambda: Decimal('0.00'))
        invalid_amount_rows = []
        amount_keys = ('debit', 'credit', 'dr', 'cr', 'balance', 'amount')
        key_amount_cache = {}
        schema_amt_keys_cache = {}
        _ASSET_OR_EXPENSE = (AccountType.ASSET, AccountType.EXPENSE)

        for idx, r in enumerate(rows, start=1):
            name = extract_account_name(r)
            if not name or name.lower() in ('total', 'totals', 'grand total'):
                continue

            dr, cr = extract_debit_credit_amounts(r)
            code = extract_account_code(r, idx)

            sig = tuple(r.keys())
            row_amt_keys = schema_amt_keys_cache.get(sig)
            if row_amt_keys is None:
                detected = []
                for key in sig:
                    is_amt_key = key_amount_cache.get(key)
                    if is_amt_key is None:
                        key_clean = str(key).lower().replace('_', ' ').replace('.', ' ')
                        is_amt_key = any(token in key_clean for token in amount_keys)
                        key_amount_cache[key] = is_amt_key
                    if is_amt_key:
                        detected.append(key)
                row_amt_keys = tuple(detected)
                schema_amt_keys_cache[sig] = row_amt_keys

            invalid_fields = []
            for key in row_amt_keys:
                value = r[key]
                if value is None or value == '':
                    continue
                if isinstance(value, int) and not isinstance(value, bool):
                    continue
                if isinstance(value, Decimal):
                    if not value.is_finite():
                        invalid_fields.append(str(key))
                elif isinstance(value, float):
                    if not math.isfinite(value):
                        invalid_fields.append(str(key))
                else:
                    s_val = str(value).strip()
                    if s_val and s_val not in ('-', '--', 'nil'):
                        if parse_indian_amount(value) is None:
                            invalid_fields.append(str(key))
            if invalid_fields:
                invalid_amount_rows.append({
                    'source_reference': r.get('_source_reference') or r.get('_source_location') or f'row:{idx}',
                    'fields': invalid_fields,
                })

            schedule_group = r.get('schedule_iii_group')
            explicit_group = bool(schedule_group and schedule_group in _VALID_SCHEDULE_III_GROUPS and schedule_group != ScheduleIIIGroup.UNCLASSIFIED)
            if not explicit_group:
                schedule_group = classify_schedule_iii(name)
            is_classified = bool(schedule_group and schedule_group != ScheduleIIIGroup.UNCLASSIFIED)
            mapping_status = 'MAPPED' if is_classified else 'UNMAPPED'

            total_dr += dr
            total_cr += cr

            net_balance = dr - cr
            bal_type = 'Dr' if net_balance >= 0 else 'Cr'
            dr_str = str(dr)
            cr_str = str(cr)
            net_str = str(net_balance)
            src_ref = r.get('_source_reference') or r.get('_source_location') or ''
            processed_accounts.append({
                'account_code': code,
                'account_name': name,
                'debit': dr_str,
                'credit': cr_str,
                'net_balance': net_str,
                'balance_type': bal_type,
                'schedule_iii_group': schedule_group,
                'mapping_status': mapping_status,
                'mapping_basis': 'source_mapping' if explicit_group else 'name_heuristic',
                'source_reference': str(src_ref)[:255] if src_ref else '',
            })

            a_type = _GROUP_TO_ACCOUNT_TYPE.get(schedule_group, AccountType.EXPENSE)
            if a_type in _ASSET_OR_EXPENSE:
                tb_groups[schedule_group] += net_balance
            else:
                tb_groups[schedule_group] += (-net_balance)

            if engagement:
                coa_map[code] = {
                    'account_code': code,
                    'account_name': name,
                    'account_type': a_type,
                    'schedule_iii_group': schedule_group,
                    'mapping_status': mapping_status,
                    'source_reference': str(r.get('_source_reference') or r.get('_source_location') or '')[:255],
                }
                ledger_map[name] = {
                    'name': name,
                    'code': code,
                    'closing_balance': abs(net_balance),
                    'closing_balance_type': bal_type,
                    'mapping_status': mapping_status,
                    'source_reference': str(r.get('_source_reference') or r.get('_source_location') or '')[:255],
                }

        diff = total_dr - total_cr
        if invalid_amount_rows:
            is_balanced = False
            status = 'INVALID_AMOUNT_DATA'
        elif not processed_accounts:
            is_balanced = False
            status = 'NOT_COMPUTED'
        else:
            is_balanced = abs(diff) < Decimal('0.005')
            status = 'BALANCED' if is_balanced else 'UNBALANCED'

        snapshot = None
        if engagement:
            from django.db import transaction
            company = engagement.company
            with transaction.atomic():
                has_existing_coas = ChartOfAccounts.objects.filter(company=company).exists()
                if not has_existing_coas:
                    new_coas = [
                        ChartOfAccounts(
                            company=company,
                            account_code=c_code,
                            account_name=c_data['account_name'],
                            account_type=c_data['account_type'],
                            schedule_iii_group=c_data['schedule_iii_group'],
                        )
                        for c_code, c_data in coa_map.items()
                    ]
                    created_coas = ChartOfAccounts.objects.bulk_create(new_coas, batch_size=2000)
                    coa_id_map = {c.account_code: c.id for c in created_coas}
                    new_ledgers = [
                        LedgerAccount(
                            company=company,
                            name=l_name,
                            code=l_data['code'],
                            coa_id=coa_id_map.get(l_data['code']),
                            closing_balance=l_data['closing_balance'],
                            closing_balance_type=l_data['closing_balance_type'],
                            mapping_status=l_data['mapping_status'],
                            source_reference=l_data['source_reference'],
                        )
                        for l_name, l_data in ledger_map.items()
                    ]
                    LedgerAccount.objects.bulk_create(new_ledgers, batch_size=2000)
                else:
                    existing_coas = {c.account_code: c for c in ChartOfAccounts.objects.filter(company=company)}
                    new_coas = []
                    update_coas = []
                    coa_id_map = {}
                    for c_code, c_data in coa_map.items():
                        if c_code in existing_coas:
                            coa_obj = existing_coas[c_code]
                            coa_obj.account_name = c_data['account_name']
                            coa_obj.account_type = c_data['account_type']
                            coa_obj.schedule_iii_group = c_data['schedule_iii_group']
                            update_coas.append(coa_obj)
                            coa_id_map[c_code] = coa_obj.id
                        else:
                            new_coas.append(ChartOfAccounts(
                                company=company,
                                account_code=c_code,
                                account_name=c_data['account_name'],
                                account_type=c_data['account_type'],
                                schedule_iii_group=c_data['schedule_iii_group'],
                            ))

                    if new_coas:
                        created_new = ChartOfAccounts.objects.bulk_create(new_coas, batch_size=2000)
                        for c in created_new:
                            coa_id_map[c.account_code] = c.id
                    if update_coas:
                        ChartOfAccounts.objects.bulk_update(update_coas, ['account_name', 'account_type', 'schedule_iii_group'], batch_size=2000)

                    existing_ledgers = {l.name: l for l in LedgerAccount.objects.filter(company=company)}
                    new_ledgers = []
                    update_ledgers = []
                    for l_name, l_data in ledger_map.items():
                        cid = coa_id_map.get(l_data['code'])
                        if l_name in existing_ledgers:
                            l_obj = existing_ledgers[l_name]
                            l_obj.code = l_data['code']
                            l_obj.coa_id = cid
                            l_obj.closing_balance = l_data['closing_balance']
                            l_obj.closing_balance_type = l_data['closing_balance_type']
                            l_obj.mapping_status = l_data['mapping_status']
                            l_obj.source_reference = l_data['source_reference']
                            update_ledgers.append(l_obj)
                        else:
                            new_ledgers.append(LedgerAccount(
                                company=company,
                                name=l_name,
                                code=l_data['code'],
                                coa_id=cid,
                                closing_balance=l_data['closing_balance'],
                                closing_balance_type=l_data['closing_balance_type'],
                                mapping_status=l_data['mapping_status'],
                                source_reference=l_data['source_reference'],
                            ))

                    if new_ledgers:
                        LedgerAccount.objects.bulk_create(new_ledgers, batch_size=2000)
                    if update_ledgers:
                        LedgerAccount.objects.bulk_update(update_ledgers, ['code', 'coa_id', 'closing_balance', 'closing_balance_type', 'mapping_status', 'source_reference'], batch_size=2000)

                payload_snapshot = processed_accounts[:5000] if len(processed_accounts) > 5000 else processed_accounts
                snapshot = TrialBalanceSnapshot.objects.create(
                    engagement=engagement,
                    document=document,
                    as_of_date=as_of_date or datetime.today().date(),
                    total_debits=total_dr,
                    total_credits=total_cr,
                    difference_amount=diff,
                    is_balanced=is_balanced,
                    status=status,
                    accounts_snapshot=payload_snapshot
                )

            # If unbalanced, raise a CRITICAL ExceptionItem under SA 500 / SA 700
            if not is_balanced:
                from apps.audit.models import ExceptionItem, ExceptionSeverity, ExceptionStatus
                ExceptionItem.objects.create(
                    engagement=engagement,
                    rule_code="RULE_TB_UNBALANCED",
                    title=f"Unbalanced Trial Balance: Variance of ₹{abs(diff):,.2f}",
                    category="ACCURACY",
                    severity=ExceptionSeverity.CRITICAL,
                    amount_involved=abs(diff),
                    explanation=(
                        f"The trial balance extracted from '{document.original_filename if document else 'source'}' "
                        f"does not balance. Total Debits: ₹{total_dr:,.2f}, Total Credits: ₹{total_cr:,.2f}. "
                        f"Difference of ₹{diff:,.2f} violates double-entry balancing rules."
                    ),
                    recommended_action=(
                        "Investigate ledger extraction omissions, unposted vouchers, or transposition errors. "
                        "Fail-closed policy: Do not finalize audit opinion or fabricate balancing entries."
                    ),
                    source_reference=(
                        "; ".join(str(item['source_reference']) for item in invalid_amount_rows[:20])
                        if invalid_amount_rows else ("; ".join(a['source_reference'] for a in processed_accounts if a.get('source_reference'))[:255] or (document.original_filename if document else "TB_Upload"))
                    ),
                    status=ExceptionStatus.OPEN
                )

        # 1. Full Cross-Check: Trial Balance vs Schedule III Balance Sheet Equilibrium
        fs_comp = TrialBalanceService.compile_financial_statements(processed_accounts, precomputed_groups=tb_groups)
        bs_assets = Decimal(fs_comp['balance_sheet']['total_assets'])
        bs_eq_liab = Decimal(fs_comp['balance_sheet']['total_equity_and_liabilities'])
        bs_variance = abs(bs_assets - bs_eq_liab)
        bs_is_balanced = bool(fs_comp['balance_sheet'].get('is_balanced'))

        if engagement and not bs_is_balanced:
            from apps.audit.models import ExceptionItem, ExceptionSeverity, ExceptionStatus
            ExceptionItem.objects.create(
                engagement=engagement,
                rule_code="RULE_BS_EQUILIBRIUM_VARIANCE",
                title=f"Balance Sheet Out of Equilibrium: Variance of ₹{bs_variance:,.2f}",
                category="ACCURACY",
                severity=ExceptionSeverity.CRITICAL,
                amount_involved=bs_variance,
                explanation=(
                    f"Schedule III Balance Sheet equation does not balance. Total Assets (₹{bs_assets:,.2f}) "
                    f"does not equal Total Equity & Liabilities (₹{bs_eq_liab:,.2f}). Variance: ₹{bs_variance:,.2f}."
                ),
                recommended_action=(
                    "Reconcile unmapped ledger classifications, closing stock valuation, or reserves movement."
                ),
                source_reference="; ".join(a['source_reference'] for a in processed_accounts if a.get('source_reference'))[:255] or (document.original_filename if document else "Financial_Statements_Compilation"),
                status=ExceptionStatus.OPEN
            )

        return {
            'total_debits': str(total_dr),
            'total_credits': str(total_cr),
            'difference_amount': str(diff),
            'exact_difference': str(diff),
            'is_balanced': is_balanced,
            'status': status,
            'invalid_amount_rows': invalid_amount_rows,
            'balance_sheet_cross_check': {
                'total_assets': str(bs_assets),
                'total_equity_and_liabilities': str(bs_eq_liab),
                'variance': str(bs_variance),
                'is_balanced': bs_is_balanced,
                'has_activity': fs_comp['balance_sheet'].get('has_activity', False),
                'mapping_review_required_count': sum(1 for account in processed_accounts if account['mapping_status'] == 'REVIEW_REQUIRED'),
                'status': 'BALANCED' if bs_is_balanced else ('NOT_ASSESSABLE' if not fs_comp['balance_sheet'].get('has_activity', False) else 'VARIANCE_DETECTED')
            },
            'accounts': processed_accounts,
            'snapshot_id': snapshot.id if snapshot else None
        }

    process_trial_balance = calculate_trial_balance

    @staticmethod
    def compile_financial_statements(accounts: list[dict], precomputed_groups: dict = None) -> dict:
        """
        Compiles the formal Schedule III Balance Sheet and Statement of Profit and Loss
        from line-by-line Trial Balance accounts according to Companies Act 2013 Division I rules.
        """
        if precomputed_groups is not None:
            groups = defaultdict(lambda: Decimal('0.00'), precomputed_groups)
        else:
            groups = defaultdict(lambda: Decimal('0.00'))
            for acc in accounts:
                grp = acc.get('schedule_iii_group')
                if not grp or grp not in _VALID_SCHEDULE_III_GROUPS or grp == ScheduleIIIGroup.UNCLASSIFIED:
                    name = acc.get('account_name') or acc.get('Particulars') or extract_account_name(acc)
                    if not name or name.lower() in ['total', 'totals', 'grand total']:
                        continue
                    grp = classify_schedule_iii(name)

                if 'debit' in acc and 'credit' in acc:
                    dr_v = acc['debit']
                    cr_v = acc['credit']
                    dr = dr_v if isinstance(dr_v, Decimal) else Decimal(str(dr_v))
                    cr = cr_v if isinstance(cr_v, Decimal) else Decimal(str(cr_v))
                else:
                    dr, cr = extract_debit_credit_amounts(acc)
                
                a_type = get_account_type_for_schedule_group(grp)
                if a_type in [AccountType.ASSET, AccountType.EXPENSE]:
                    groups[grp] += (dr - cr)
                else:
                    groups[grp] += (cr - dr)

        # Track unclassified accounts without artificial balancing plugs
        unclass = groups[ScheduleIIIGroup.UNCLASSIFIED]
        has_unclassified = abs(unclass) > Decimal('0.00')
        mapping_review_count = 0
        for account in accounts:
            mapped_group = account.get('schedule_iii_group')
            explicit_mapping = mapped_group in _VALID_SCHEDULE_III_GROUPS and mapped_group != ScheduleIIIGroup.UNCLASSIFIED
            status = account.get('mapping_status')
            if status in ('UNMAPPED', 'REVIEW_REQUIRED') or (not status and not explicit_mapping):
                mapping_review_count += 1

        # Subledger GAAP Reclassifications for Schedule III presentation:
        # Bank Overdraft (Negative Cash & Bank -> Short-Term Borrowings)
        if groups[ScheduleIIIGroup.CASH_EQUIVALENTS] < Decimal('0.00'):
            groups[ScheduleIIIGroup.SHORT_TERM_BORROWINGS] += abs(groups[ScheduleIIIGroup.CASH_EQUIVALENTS])
            groups[ScheduleIIIGroup.CASH_EQUIVALENTS] = Decimal('0.00')

        # Advance to Vendors (Debit balance in Trade Payables -> Other Current Assets)
        if groups[ScheduleIIIGroup.TRADE_PAYABLES] < Decimal('0.00'):
            groups[ScheduleIIIGroup.OTHER_CURRENT_ASSETS] += abs(groups[ScheduleIIIGroup.TRADE_PAYABLES])
            groups[ScheduleIIIGroup.TRADE_PAYABLES] = Decimal('0.00')

        # Advance from Customers (Credit balance in Trade Receivables -> Other Current Liabilities)
        if groups[ScheduleIIIGroup.TRADE_RECEIVABLES] < Decimal('0.00'):
            groups[ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES] += abs(groups[ScheduleIIIGroup.TRADE_RECEIVABLES])
            groups[ScheduleIIIGroup.TRADE_RECEIVABLES] = Decimal('0.00')

        # 1. Statement of Profit and Loss
        rev_ops = max(Decimal('0.00'), groups[ScheduleIIIGroup.REVENUE_OPERATIONS])
        oth_inc = max(Decimal('0.00'), groups[ScheduleIIIGroup.OTHER_INCOME])
        tot_rev = rev_ops + oth_inc

        c_mat = max(Decimal('0.00'), groups[ScheduleIIIGroup.COST_OF_MATERIALS])
        emp_exp = max(Decimal('0.00'), groups[ScheduleIIIGroup.EMPLOYEE_BENEFITS])
        fin_cost = max(Decimal('0.00'), groups[ScheduleIIIGroup.FINANCE_COSTS])
        depn = max(Decimal('0.00'), groups[ScheduleIIIGroup.DEPRECIATION_AMORT])
        oth_exp = max(Decimal('0.00'), groups[ScheduleIIIGroup.OTHER_EXPENSES])
        tot_exp = c_mat + emp_exp + fin_cost + depn + oth_exp

        pbt = tot_rev - tot_exp
        tax_expense = max(Decimal('0.00'), groups[ScheduleIIIGroup.TAX_EXPENSE])
        pat = pbt - tax_expense

        # 2. Balance Sheet - Equity & Liabilities
        share_cap = max(Decimal('0.00'), groups[ScheduleIIIGroup.SHARE_CAPITAL])
        # Reserves & Surplus can be negative in case of accumulated losses / drawings
        reserves = groups[ScheduleIIIGroup.RESERVES_SURPLUS] + pat
        shareholders_funds = share_cap + reserves

        lt_borrowings = max(Decimal('0.00'), groups[ScheduleIIIGroup.LONG_TERM_BORROWINGS])
        dt_liab = max(Decimal('0.00'), groups[ScheduleIIIGroup.DEFERRED_TAX_LIABILITY])
        lt_prov = max(Decimal('0.00'), groups[ScheduleIIIGroup.LONG_TERM_PROVISIONS])
        non_current_liabilities = lt_borrowings + dt_liab + lt_prov

        st_borrowings = max(Decimal('0.00'), groups[ScheduleIIIGroup.SHORT_TERM_BORROWINGS])
        trade_payables = max(Decimal('0.00'), groups[ScheduleIIIGroup.TRADE_PAYABLES])
        oth_cur_liab = max(Decimal('0.00'), groups[ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES])
        st_prov = max(Decimal('0.00'), groups[ScheduleIIIGroup.SHORT_TERM_PROVISIONS])
        current_liabilities = st_borrowings + trade_payables + oth_cur_liab + st_prov

        total_equity_and_liabilities = shareholders_funds + non_current_liabilities + current_liabilities

        # 3. Balance Sheet - Assets
        ppe = max(Decimal('0.00'), groups[ScheduleIIIGroup.PPE])
        intangible = max(Decimal('0.00'), groups[ScheduleIIIGroup.INTANGIBLE])
        nc_invest = max(Decimal('0.00'), groups[ScheduleIIIGroup.NON_CURRENT_INVESTMENTS])
        dt_asset = max(Decimal('0.00'), groups[ScheduleIIIGroup.DEFERRED_TAX_ASSET])
        lt_loans = max(Decimal('0.00'), groups[ScheduleIIIGroup.LONG_TERM_LOANS_ADV])
        non_current_assets = ppe + intangible + nc_invest + dt_asset + lt_loans

        inventories = max(Decimal('0.00'), groups[ScheduleIIIGroup.INVENTORIES])
        trade_rec = max(Decimal('0.00'), groups[ScheduleIIIGroup.TRADE_RECEIVABLES])
        cash_eq = max(Decimal('0.00'), groups[ScheduleIIIGroup.CASH_EQUIVALENTS])
        st_loans = max(Decimal('0.00'), groups[ScheduleIIIGroup.SHORT_TERM_LOANS])
        oth_cur_assets = max(Decimal('0.00'), groups[ScheduleIIIGroup.OTHER_CURRENT_ASSETS])
        current_assets = inventories + trade_rec + cash_eq + st_loans + oth_cur_assets

        total_assets = non_current_assets + current_assets

        bs_diff = abs(total_equity_and_liabilities - total_assets)
        has_balance_sheet_activity = any(
            abs(groups[group]) > Decimal('0.00')
            for group in (
                ScheduleIIIGroup.PPE, ScheduleIIIGroup.INTANGIBLE, ScheduleIIIGroup.NON_CURRENT_INVESTMENTS,
                ScheduleIIIGroup.DEFERRED_TAX_ASSET, ScheduleIIIGroup.LONG_TERM_LOANS_ADV,
                ScheduleIIIGroup.INVENTORIES, ScheduleIIIGroup.TRADE_RECEIVABLES, ScheduleIIIGroup.CASH_EQUIVALENTS,
                ScheduleIIIGroup.SHORT_TERM_LOANS, ScheduleIIIGroup.OTHER_CURRENT_ASSETS,
                ScheduleIIIGroup.SHARE_CAPITAL, ScheduleIIIGroup.RESERVES_SURPLUS,
                ScheduleIIIGroup.LONG_TERM_BORROWINGS, ScheduleIIIGroup.DEFERRED_TAX_LIABILITY,
                ScheduleIIIGroup.LONG_TERM_PROVISIONS, ScheduleIIIGroup.SHORT_TERM_BORROWINGS,
                ScheduleIIIGroup.TRADE_PAYABLES, ScheduleIIIGroup.OTHER_CURRENT_LIABILITIES,
                ScheduleIIIGroup.SHORT_TERM_PROVISIONS,
            )
        )
        is_balanced = (
            (bs_diff < Decimal('1.00')) and not has_unclassified and has_balance_sheet_activity and mapping_review_count == 0
            and total_assets > Decimal('0.00') and total_equity_and_liabilities > Decimal('0.00')
        )

        # 4. Mandatory Statutory Schedule III Analytical Ratios & Operating Cycle Formulas
        # Handled with complete Division I & II statutory definitions, explicit None for 0-denominators / negative equity
        cur_ratio = round(float(current_assets / current_liabilities), 2) if current_liabilities > 0 else None
        quick_ratio = round(float((current_assets - inventories) / current_liabilities), 2) if current_liabilities > 0 else None
        cash_ratio = round(float(cash_eq / current_liabilities), 2) if current_liabilities > 0 else None
        
        total_debt = lt_borrowings + st_borrowings
        debt_equity = round(float(total_debt / shareholders_funds), 2) if shareholders_funds > 0 else None
        
        debt_service_due = fin_cost + st_borrowings
        dscr = round(float((pat + depn + fin_cost) / debt_service_due), 2) if debt_service_due > 0 else None
        
        roe = round(float(pat / shareholders_funds * 100), 2) if shareholders_funds > 0 else None
        inv_turnover = round(float(c_mat / inventories), 2) if (inventories > 0 and c_mat > 0) else None
        debtors_turnover = round(float(rev_ops / trade_rec), 2) if (trade_rec > 0 and rev_ops > 0) else None
        
        net_purchases_and_expenses = c_mat + oth_exp
        creditors_turnover = round(float(net_purchases_and_expenses / trade_payables), 2) if (trade_payables > 0 and net_purchases_and_expenses > 0) else None
        
        working_capital = current_assets - current_liabilities
        working_cap_turnover = round(float(rev_ops / working_capital), 2) if (working_capital > 0 and rev_ops > 0) else None
        
        npm = round(float(pat / rev_ops * 100), 2) if rev_ops > 0 else None
        
        ebit = pbt + fin_cost
        capital_employed = shareholders_funds + lt_borrowings
        roce = round(float(ebit / capital_employed * 100), 2) if capital_employed > 0 else None
        
        roi = round(float(oth_inc / nc_invest * 100), 2) if nc_invest > 0 else None
        
        ebitda = pbt + fin_cost + depn
        op_margin = round(float(ebitda / rev_ops * 100), 2) if rev_ops > 0 else None
        gp_margin = round(float((rev_ops - c_mat) / rev_ops * 100), 2) if rev_ops > 0 else None
        icr = round(float(ebit / fin_cost), 2) if fin_cost > 0 else None
        
        debtors_days = round(float((trade_rec / rev_ops) * 365), 1) if rev_ops > 0 else None
        creditors_days = round(float((trade_payables / net_purchases_and_expenses) * 365), 1) if net_purchases_and_expenses > 0 else None
        inventory_days = round(float((inventories / c_mat) * 365), 1) if c_mat > 0 else None
        operating_cycle_days = round((inventory_days or 0) + (debtors_days or 0) - (creditors_days or 0), 1) if (inventory_days is not None or debtors_days is not None or creditors_days is not None) else None

        return {
            'balance_sheet': {
                'total_equity_and_liabilities': str(total_equity_and_liabilities),
                'total_assets': str(total_assets),
                'equity_and_liabilities': {
                    'shareholders_funds': {
                        'share_capital': str(share_cap),
                        'reserves_and_surplus': str(reserves),
                        'total': str(shareholders_funds)
                    },
                    'non_current_liabilities': {
                        'long_term_borrowings': str(lt_borrowings),
                        'deferred_tax_liabilities': str(dt_liab),
                        'long_term_provisions': str(lt_prov),
                        'total': str(non_current_liabilities)
                    },
                    'current_liabilities': {
                        'short_term_borrowings': str(st_borrowings),
                        'trade_payables': str(trade_payables),
                        'other_current_liabilities': str(oth_cur_liab),
                        'short_term_provisions': str(st_prov),
                        'total': str(current_liabilities)
                    },
                    'total_equity_and_liabilities': str(total_equity_and_liabilities)
                },
                'assets': {
                    'non_current_assets': {
                        'property_plant_and_equipment': str(ppe),
                        'property_plant_equipment': str(ppe),
                        'intangible_assets': str(intangible),
                        'non_current_investments': str(nc_invest),
                        'deferred_tax_assets': str(dt_asset),
                        'long_term_loans_and_advances': str(lt_loans),
                        'total': str(non_current_assets)
                    },
                    'current_assets': {
                        'inventories': str(inventories),
                        'trade_receivables': str(trade_rec),
                        'cash_and_cash_equivalents': str(cash_eq),
                        'short_term_loans_and_advances': str(st_loans),
                        'other_current_assets': str(oth_cur_assets),
                        'total': str(current_assets)
                    },
                    'total_assets': str(total_assets)
                },
                'is_balanced': is_balanced,
                'difference': str(bs_diff),
                'has_activity': has_balance_sheet_activity,
                'has_unclassified_balance': has_unclassified,
                'mapping_review_required_count': mapping_review_count,
            },
            'profit_and_loss': {
                'revenue_from_operations': str(rev_ops),
                'other_income': str(oth_inc),
                'total_revenue': str(tot_rev),
                'revenue': {
                    'revenue_from_operations': str(rev_ops),
                    'other_income': str(oth_inc),
                    'total_revenue': str(tot_rev)
                },
                'expenses': {
                    'cost_of_materials_consumed': str(c_mat),
                    'employee_benefits_expense': str(emp_exp),
                    'finance_costs': str(fin_cost),
                    'depreciation_and_amortization': str(depn),
                    'depreciation_amortization': str(depn),
                    'other_expenses': str(oth_exp),
                    'total_expenses': str(tot_exp)
                },
                'profit_before_tax': str(pbt),
                'pbt': str(pbt),
                'tax_expense': str(tax_expense),
                'tax_provision': '0.00',
                'profit_after_tax': str(pat),
                'pat': str(pat)
            },
            'ratios': {
                # 11 Schedule III Mandated Analytical Ratios:
                'current_ratio': cur_ratio,
                'debt_equity': debt_equity,
                'debt_equity_ratio': debt_equity,
                'debt_service_coverage_ratio': dscr,
                'dscr': dscr,
                'return_on_equity': roe,
                'roe_pct': roe,
                'inventory_turnover_ratio': inv_turnover,
                'inventory_turnover': inv_turnover,
                'trade_receivables_turnover_ratio': debtors_turnover,
                'debtors_turnover': debtors_turnover,
                'trade_payables_turnover_ratio': creditors_turnover,
                'creditors_turnover': creditors_turnover,
                'net_capital_turnover_ratio': working_cap_turnover,
                'working_capital_turnover': working_cap_turnover,
                'net_profit_margin_pct': npm,
                'npm': npm,
                'roce_pct': roce,
                'roce': roce,
                'return_on_investment': roi,
                'roi_pct': roi,

                # Core Liquidity, Solvency & Operating Metrics:
                'quick_ratio': quick_ratio,
                'cash_ratio': cash_ratio,
                'operating_margin_pct': op_margin,
                'gross_profit_margin_pct': gp_margin,
                'interest_coverage_ratio': icr,
                'icr': icr,
                'debtors_collection_period_days': debtors_days,
                'creditors_payment_period_days': creditors_days,
                'inventory_holding_period_days': inventory_days,
                'operating_cycle_days': operating_cycle_days
            }
        }

    @staticmethod
    def get_movement_analysis(engagement):
        """
        Computes comprehensive account movements for every ledger account:
        Opening balance, total period debits, total period credits, net movement,
        closing balance, and roll-forward verification status.
        """
        company = engagement.company
        ledgers = LedgerAccount.objects.filter(company=company).select_related('coa')
        
        movements = []
        grand_opening_dr = Decimal('0.00')
        grand_opening_cr = Decimal('0.00')
        grand_period_dr = Decimal('0.00')
        grand_period_cr = Decimal('0.00')
        grand_closing_dr = Decimal('0.00')
        grand_closing_cr = Decimal('0.00')

        for l in ledgers:
            txns = Transaction.objects.filter(engagement=engagement, ledger_account=l)
            tot_dr = sum((t.debit_amount for t in txns), Decimal('0.00'))
            tot_cr = sum((t.credit_amount for t in txns), Decimal('0.00'))

            op = l.opening_balance
            op_net = op if l.opening_balance_type == 'Dr' else -op
            expected_net = op_net + tot_dr - tot_cr
            actual_net = l.closing_balance if l.closing_balance_type == 'Dr' else -l.closing_balance

            is_rollforward_valid = abs(expected_net - actual_net) < Decimal('0.01')
            net_movement = tot_dr - tot_cr

            sch_grp = l.coa.schedule_iii_group if l.coa else ScheduleIIIGroup.UNCLASSIFIED
            is_suspense = l.is_suspense or sch_grp == ScheduleIIIGroup.UNCLASSIFIED

            # Aggregate grand totals
            if l.opening_balance_type == 'Dr':
                grand_opening_dr += l.opening_balance
            else:
                grand_opening_cr += l.opening_balance

            grand_period_dr += tot_dr
            grand_period_cr += tot_cr

            if l.closing_balance_type == 'Dr':
                grand_closing_dr += l.closing_balance
            else:
                grand_closing_cr += l.closing_balance

            movements.append({
                'account_id': l.id,
                'account_code': l.code or (l.coa.account_code if l.coa else ''),
                'account_name': l.name,
                'schedule_iii_group': sch_grp,
                'is_suspense': is_suspense,
                'is_reconciled': l.is_reconciled,
                'opening_balance': str(l.opening_balance),
                'opening_balance_type': l.opening_balance_type,
                'period_debits': str(tot_dr),
                'period_credits': str(tot_cr),
                'net_movement': str(net_movement),
                'closing_balance': str(l.closing_balance),
                'closing_balance_type': l.closing_balance_type,
                'is_rollforward_valid': is_rollforward_valid,
                'rollforward_variance': str(abs(expected_net - actual_net))
            })

        return {
            'engagement_id': engagement.id,
            'company_name': company.name,
            'financial_year': engagement.financial_year.label,
            'total_accounts': len(movements),
            'grand_opening_debits': str(grand_opening_dr),
            'grand_opening_credits': str(grand_opening_cr),
            'grand_period_debits': str(grand_period_dr),
            'grand_period_credits': str(grand_period_cr),
            'grand_closing_debits': str(grand_closing_dr),
            'grand_closing_credits': str(grand_closing_cr),
            'accounts': movements
        }


class GeneralLedgerScrutinyService:
    @staticmethod
    def import_and_scrutinize(engagement, document, extracted_objs: list):
        """
        Parses vouchers from extracted general ledger records, creates Transaction records,
        and triggers forensic scrutiny and audit procedures.
        """
        # Delete any previous transactions from this document to support safe retries
        Transaction.objects.filter(engagement=engagement, document=document).delete()

        # Pre-cache existing ledger accounts to eliminate N database queries
        ledgers_by_name = {l.name.lower(): l for l in LedgerAccount.objects.filter(company=engagement.company)}
        ledgers_by_code = {str(l.code).strip(): l for l in LedgerAccount.objects.filter(company=engagement.company) if l.code}

        created_txns = []
        for obj in extracted_objs:
            raw = obj.raw_data or {}
            norm = obj.normalized_data or {}
            data = {**raw, **norm}

            # Locate date
            date_val = None
            for k in ['Posting_Date', 'posting_date', 'Posting Date', 'date', 'Date', 'txn date', 'Txn Date', 'voucher date', 'Voucher Date', 'Vch Date']:
                val = data.get(k)
                if val:
                    val_str = str(val).split()[0].strip()
                    for fmt in ['%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d']:
                        try:
                            date_val = datetime.strptime(val_str, fmt).date()
                            break
                        except (ValueError, TypeError):
                            pass
                    if date_val:
                        break

            if not date_val:
                date_val = engagement.financial_year.end_date

            vch_num = f"ROW-{obj.row_index}"
            for k in ['Voucher_No', 'voucher_no', 'Voucher No', 'voucher no', 'vch no', 'Document_Ref', 'document_ref', 'Chq / Ref No', 'Ref No', 'Invoice No', 'Bill No']:
                if k in data and data[k]:
                    vch_num = str(data[k]).strip()
                    break

            account_name = ''
            for k in ['Account_Name', 'account_name', 'Account Name', 'particulars', 'Particulars', 'ledger', 'Ledger', 'account', 'Account']:
                if k in data and data[k]:
                    account_name = str(data[k]).strip()
                    break

            acc_code = ''
            for k in ['Account_Code', 'account_code', 'Account Code', 'code', 'Code']:
                if k in data and data[k]:
                    acc_code = str(data[k]).strip()
                    break

            counterparty = ''
            for k in ['Counterparty', 'counterparty', 'party', 'Party', 'party name', 'Party Name', 'vendor', 'supplier', 'customer']:
                if k in data and data[k]:
                    counterparty = str(data[k]).strip()
                    break

            narration = ''
            for k in ['Narration', 'narration', 'description', 'Description', 'Remarks', 'remarks']:
                if k in data and data[k]:
                    narration = str(data[k]).strip()
                    break

            def _parse_dec(val):
                if val is None:
                    return Decimal('0.00')
                clean = str(val).replace(',', '').replace('₹', '').replace(' ', '').strip()
                try:
                    return Decimal(clean) if clean else Decimal('0.00')
                except Exception:
                    return Decimal('0.00')

            dr = Decimal('0.00')
            cr = Decimal('0.00')
            for k in ['Debit_INR', 'debit_inr', 'Debit (INR)', 'debit', 'Debit', 'dr', 'Dr', 'debit_amount', 'Withdrawal']:
                if k in data and data[k] is not None:
                    d = _parse_dec(data[k])
                    if d > Decimal('0.00'):
                        dr = d
                        break

            for k in ['Credit_INR', 'credit_inr', 'Credit (INR)', 'credit', 'Credit', 'cr', 'Cr', 'credit_amount', 'Deposit']:
                if k in data and data[k] is not None:
                    c = _parse_dec(data[k])
                    if c > Decimal('0.00'):
                        cr = c
                        break

            # Skip header lines or zero amount records
            if dr == 0 and cr == 0:
                continue

            # Match or create LedgerAccount
            ledger = None
            if acc_code and acc_code in ledgers_by_code:
                ledger = ledgers_by_code[acc_code]
            elif account_name and account_name.lower() in ledgers_by_name:
                ledger = ledgers_by_name[account_name.lower()]
            else:
                if not account_name:
                    account_name = f"Account {acc_code}" if acc_code else "General Operating Expenses"
                ledger, _ = LedgerAccount.objects.get_or_create(
                    company=engagement.company,
                    name=account_name,
                    defaults={'code': acc_code, 'closing_balance': dr if dr > 0 else cr}
                )
                ledgers_by_name[account_name.lower()] = ledger
                if acc_code:
                    ledgers_by_code[acc_code] = ledger

            vch_type = VoucherType.PAYMENT if dr > 0 and 'cash' in account_name.lower() else VoucherType.JOURNAL
            if 'sales' in account_name.lower() or 'revenue' in account_name.lower():
                vch_type = VoucherType.SALES
            elif 'purchase' in account_name.lower():
                vch_type = VoucherType.PURCHASE

            txn = Transaction(
                engagement=engagement,
                document=document,
                ledger_account=ledger,
                voucher_number=vch_num,
                voucher_type=vch_type,
                date=date_val,
                counterparty=counterparty,
                narration=narration,
                debit_amount=dr,
                credit_amount=cr,
                source_reference=obj.source_location
            )
            created_txns.append(txn)

        if created_txns:
            created_txns = Transaction.objects.bulk_create(created_txns)

            # Recalculate closing balances from GL transactions ONLY when no authoritative Trial Balance exists
            # (when a Trial Balance exists, its closing balances already incorporate Opening + Period Movements).
            has_existing_tb = TrialBalanceSnapshot.objects.filter(engagement=engagement).exists()
            if not has_existing_tb:
                involved_ledgers = set(txn.ledger_account for txn in created_txns if txn.ledger_account)
                for ledger in involved_ledgers:
                    ledger_txns = Transaction.objects.filter(ledger_account=ledger, engagement=engagement)
                    total_dr = sum((t.debit_amount for t in ledger_txns), Decimal('0.00'))
                    total_cr = sum((t.credit_amount for t in ledger_txns), Decimal('0.00'))
                    net = total_dr - total_cr
                    ledger.closing_balance = abs(net)
                    ledger.closing_balance_type = 'Dr' if net >= Decimal('0.00') else 'Cr'
                    ledger.save(update_fields=['closing_balance', 'closing_balance_type'])

                # Synthesize authoritative TrialBalanceSnapshot from General Ledger transactions
                accounts_snapshot = []
                all_company_ledgers = LedgerAccount.objects.filter(company=engagement.company).select_related('coa')
                tot_dr = Decimal('0.00')
                tot_cr = Decimal('0.00')
                for l in all_company_ledgers:
                    dr_amt = l.closing_balance if l.closing_balance_type == 'Dr' else Decimal('0.00')
                    cr_amt = l.closing_balance if l.closing_balance_type == 'Cr' else Decimal('0.00')
                    tot_dr += dr_amt
                    tot_cr += cr_amt
                    sch_grp = l.coa.schedule_iii_group if l.coa else classify_schedule_iii(l.name)
                    major_head = l.coa.account_type if l.coa else get_account_type_for_schedule_group(sch_grp)
                    accounts_snapshot.append({
                        'account_code': l.code or '',
                        'account_name': l.name,
                        'code': l.code or '',
                        'name': l.name,
                        'debit': str(dr_amt),
                        'credit': str(cr_amt),
                        'net_balance': str(dr_amt - cr_amt),
                        'balance_type': l.closing_balance_type,
                        'schedule_iii_group': sch_grp,
                        'mapping_status': 'MAPPED' if sch_grp != ScheduleIIIGroup.UNCLASSIFIED else 'UNMAPPED',
                        'major_head': major_head,
                        'sub_head': sch_grp,
                        'closing_balance': str(l.closing_balance),
                        'closing_balance_type': l.closing_balance_type,
                        'debit_amount': str(dr_amt),
                        'credit_amount': str(cr_amt),
                    })
                diff = abs(tot_dr - tot_cr)
                is_bal = (diff < Decimal('0.01'))
                as_of_dt = engagement.financial_year.end_date if (engagement.financial_year and engagement.financial_year.end_date) else datetime.today().date()
                TrialBalanceSnapshot.objects.create(
                    engagement=engagement,
                    as_of_date=as_of_dt,
                    total_debits=tot_dr,
                    total_credits=tot_cr,
                    difference_amount=diff,
                    is_balanced=is_bal,
                    status='BALANCED' if is_bal else 'UNBALANCED',
                    accounts_snapshot=accounts_snapshot
                )

            GeneralLedgerScrutinyService.scrutinize_transactions(created_txns)

            # Comprehensive Financial Data Validation Engine
            from apps.accounting.validation import FinancialDataValidationService
            FinancialDataValidationService.validate_reporting_periods(engagement, created_txns)
            FinancialDataValidationService.validate_amounts_and_debit_credit(created_txns)
            FinancialDataValidationService.detect_duplicate_candidates(engagement, created_txns)
            FinancialDataValidationService.validate_account_mappings(engagement.company, engagement)
            FinancialDataValidationService.validate_abnormal_account_balances(engagement)

            from apps.audit.services import AuditProcedureRunner
            AuditProcedureRunner.run_all_procedures(engagement)

        return created_txns

    @staticmethod
    def scrutinize_transactions(transactions: list[Transaction]):
        """
        Executes comprehensive audit scrutiny over general ledger transactions:
        1. Round amounts
        2. Section 40A(3) cash expense limit > ₹10,000
        3. Weekend postings
        4. Empty or suspicious narrations
        5. Sequence gaps in voucher numbers
        6. Benford's Law distribution of amounts
        """
        flagged_transactions = []
        first_digits = defaultdict(int)
        total_valid_digits = 0
        voucher_sequences = defaultdict(list)

        for txn in transactions:
            flags = []
            amt = txn.debit_amount if txn.debit_amount > 0 else txn.credit_amount
            acc_name_lower = txn.ledger_account.name.lower() if txn.ledger_account else ""

            # 1. Round amount and round payment test (multiples of 10,000, 50,000, 1,00,000)
            if amt >= Decimal('10000.00') and (amt % Decimal('10000.00')) == Decimal('0.00'):
                flags.append("ROUND_AMOUNT")
                is_payment = (
                    txn.voucher_type == VoucherType.PAYMENT or
                    txn.debit_amount > Decimal('0.00') or
                    any(p in acc_name_lower for p in ['bank', 'cash', 'payable', 'creditor'])
                )
                if is_payment:
                    flags.append("ROUND_NUMBER_PAYMENT")

            # 2. Section 40A(3) Cash limit check (> ₹10,000 in cash payment)
            narration_low = (txn.narration or '').lower()
            is_cash_voucher = (
                'cash' in acc_name_lower
                or 'cash' in (txn.counterparty or '').lower()
                or any(p in narration_low for p in ['cash paid', 'paid in cash', 'by cash', 'cash payment', 'petty cash'])
            )
            if is_cash_voucher and amt > Decimal('10000.00'):
                flags.append("SECTION_40A3_CASH_LIMIT_EXCEEDED")

            # 3. Sunday transaction & Weekend posting test (Sunday = 6, Saturday = 5)
            if txn.date.weekday() == 6:
                flags.append("SUNDAY_TRANSACTION")
                flags.append("WEEKEND_POSTING")
            elif txn.date.weekday() == 5:
                flags.append("WEEKEND_POSTING")

            # 4. Large Miscellaneous Expenses check (>= ₹25,000 in vague/misc accounts)
            is_misc_account = any(k in acc_name_lower for k in [
                'miscellaneous', 'misc', 'sundry expenses', 'sundry expense', 'general expenses', 'other expenses'
            ])
            if is_misc_account and amt >= Decimal('25000.00'):
                flags.append("LARGE_MISCELLANEOUS_EXPENSE")

            # 5. Unusual or empty narration
            narration_clean = (txn.narration or '').strip().lower()
            if not narration_clean:
                flags.append("MISSING_NARRATION")
            elif any(term in narration_clean for term in ['rectify', 'adjust', 'dummy', 'temp', 'round off']):
                flags.append("SUSPICIOUS_NARRATION")

            # 6. Extract first significant digit for Benford's Law
            if amt > Decimal('0.00'):
                s_amt = str(amt).replace('.', '').lstrip('0')
                if s_amt:
                    digit = int(s_amt[0])
                    if 1 <= digit <= 9:
                        first_digits[digit] += 1
                        total_valid_digits += 1

            # 6. Voucher sequence collection
            v_num = txn.voucher_number
            digits_in_v = ''.join(c for c in v_num if c.isdigit())
            prefix_in_v = ''.join(c for c in v_num if not c.isdigit())
            if digits_in_v:
                try:
                    voucher_sequences[prefix_in_v].append(int(digits_in_v))
                except ValueError:
                    pass

            if flags:
                txn.is_unusual = True
                txn.risk_flags = flags
                txn.save(update_fields=['is_unusual', 'risk_flags'])
                flagged_transactions.append({
                    'id': txn.id,
                    'voucher_number': txn.voucher_number,
                    'date': txn.date.isoformat(),
                    'account': txn.ledger_account.name,
                    'amount': str(amt),
                    'risk_flags': flags,
                    'narration': txn.narration
                })

        # Calculate Benford's Law statistics
        benford_analysis = {}
        chi_square_stat = 0.0
        for d in range(1, 10):
            obs_count = first_digits[d]
            obs_pct = (obs_count / total_valid_digits) if total_valid_digits > 0 else 0.0
            exp_pct = BENFORD_EXPECTED[d]
            exp_count = exp_pct * total_valid_digits

            if exp_count > 0:
                chi_square_stat += ((obs_count - exp_count) ** 2) / exp_count

            benford_analysis[d] = {
                'digit': d,
                'observed_count': obs_count,
                'observed_pct': round(obs_pct * 100, 2),
                'expected_pct': round(exp_pct * 100, 2),
                'deviation': round((obs_pct - exp_pct) * 100, 2)
            }

        # Sequence gap detection
        sequence_gaps = []
        for prefix, nums in voucher_sequences.items():
            sorted_nums = sorted(set(nums))
            if len(sorted_nums) > 1:
                for idx in range(len(sorted_nums) - 1):
                    current_num = sorted_nums[idx]
                    next_num = sorted_nums[idx + 1]
                    if next_num - current_num > 1:
                        missing_range = list(range(current_num + 1, min(next_num, current_num + 20)))
                        sequence_gaps.append({
                            'series_prefix': prefix,
                            'gap_start': current_num,
                            'gap_end': next_num,
                            'missing_count': next_num - current_num - 1,
                            'sample_missing': [f"{prefix}{m}" for m in missing_range[:5]]
                        })

        return {
            'total_scrutinized': len(transactions),
            'flagged_count': len(flagged_transactions),
            'flagged_transactions': flagged_transactions,
            'benford_analysis': list(benford_analysis.values()),
            'benford_chi_square': round(chi_square_stat, 2),
            'benford_conformity': 'CONFORMING' if chi_square_stat < 15.5 else 'ANOMALY_REQUIRING_SCRUTINY',
            'sa_240_disclaimer': (
                "In accordance with SA 240, statistical tests and Benford's Law analysis serve as risk indicators "
                "to direct substantive testing. The presence of statistical deviation or unusual transaction patterns "
                "warrants professional inquiry and does not establish intentional fraud without corroborating evidence."
            ),
            'sequence_gaps': sequence_gaps
        }
