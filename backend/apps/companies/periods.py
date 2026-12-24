import re
from datetime import date


_INDIAN_FY_RE = re.compile(r"^\s*(?:FY\s*)?(20\d{2})\s*[-/–]\s*(\d{2}|20\d{2})\s*$", re.IGNORECASE)


def parse_indian_fy_label(label: str):
    """Resolve labels such as `FY 2024-25` to April–March dates; reject guesses."""
    match = _INDIAN_FY_RE.match(str(label or ""))
    if not match:
        return None
    start_year = int(match.group(1))
    end_token = match.group(2)
    end_year = int(end_token) if len(end_token) == 4 else (start_year // 100) * 100 + int(end_token)
    if end_year != start_year + 1:
        return None
    return date(start_year, 4, 1), date(end_year, 3, 31)


def format_period_label(start_date, end_date):
    return f"P-{start_date:%y%m%d}-{end_date:%y%m%d}"


def derive_indian_fy_from_dates(dates):
    """Derive one Indian FY only when every dated source row belongs to that FY."""
    normalized = sorted({value.date() if hasattr(value, "date") else value for value in dates if value})
    if not normalized:
        return None
    starts = {date(value.year if value.month >= 4 else value.year - 1, 4, 1) for value in normalized}
    if len(starts) != 1:
        return None
    start = starts.pop()
    end = date(start.year + 1, 3, 31)
    return {
        "label": f"FY {start.year}-{str(end.year)[-2:]}",
        "start_date": start,
        "end_date": end,
        "source_date_min": normalized[0],
        "source_date_max": normalized[-1],
        "source_date_count": len(normalized),
    }
