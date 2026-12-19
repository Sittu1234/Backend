"""Two-way lead sync with one Google Sheet.

Sheet edits update the lead. Lead edits in SPARS are written back to the same row.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import User

from .crm_views import valid_mobile
from .models import Lead, LeadSheetLink

_local = threading.local()

HEADER = [
    ("lead_number", "Lead Number"),
    ("company_name", "Company / Customer Name"),
    ("contact_person", "Contact Person"),
    ("mobile", "Mobile Number"),
    ("email", "Email Address"),
    ("city", "City"),
    ("state", "State"),
    ("address", "Complete Address"),
    ("product_interest", "Product Interest"),
    ("source", "Source"),
    ("status", "Status"),
    ("assigned_to", "Assigned To"),
    ("notes", "Remarks"),
]

ALIASES = {
    "lead number": "lead_number",
    "lead id": "lead_number",
    "lead no": "lead_number",
    "company / customer name": "company_name",
    "company name": "company_name",
    "name / company": "company_name",
    "name": "company_name",
    "company": "company_name",
    "contact person": "contact_person",
    "contact": "contact_person",
    "mobile number": "mobile",
    "mobile": "mobile",
    "phone": "mobile",
    "email address": "email",
    "email": "email",
    "city": "city",
    "state": "state",
    "complete address": "address",
    "address": "address",
    "product interest": "product_interest",
    "product": "product_interest",
    "source": "source",
    "lead source": "source",
    "status": "status",
    "assigned to": "assigned_to",
    "assign to": "assigned_to",
    "assignee": "assigned_to",
    "remarks": "notes",
    "notes": "notes",
    "note": "notes",
    "lead priority": "heat",
    "priority": "heat",
    "heat": "heat",
}


class SheetError(Exception):
    pass


def configured():
    return bool(getattr(settings, "GOOGLE_SHEET_ID", "") and getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", ""))


def _service():
    import json

    sheet_id = getattr(settings, "GOOGLE_SHEET_ID", "")
    key_path = getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", "")
    raw_json = (os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if not sheet_id:
        raise SheetError("GOOGLE_SHEET_ID is empty in backend .env")
    if not raw_json and (not key_path or not os.path.isfile(key_path)):
        raise SheetError(
            "google-service-account.json is missing. Download the JSON key into the backend folder "
            "and share the Google Sheet with that service account email as Editor."
        )
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    if raw_json:
        creds = service_account.Credentials.from_service_account_info(json.loads(raw_json), scopes=scopes)
    else:
        creds = service_account.Credentials.from_service_account_file(key_path, scopes=scopes)
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    return service, sheet_id, creds.service_account_email


def _first_sheet_title(service, sheet_id):
    meta = service.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties.title").execute()
    sheets = meta.get("sheets") or []
    if not sheets:
        raise SheetError("The Google Sheet has no tabs.")
    return sheets[0]["properties"]["title"]


def _col(index):
    name = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    return name


def _read(service, sheet_id, title):
    end = _col(max(len(HEADER), 26) - 1)
    res = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range=f"'{title}'!A1:{end}2000")
        .execute()
    )
    return res.get("values") or []


def _write_row(service, sheet_id, title, row_number, values):
    _write_rows(service, sheet_id, title, row_number, [values])


def _write_rows(service, sheet_id, title, start_row, matrix):
    if not matrix:
        return
    width = max(len(row) for row in matrix)
    end = _col(width - 1)
    end_row = start_row + len(matrix) - 1
    (
        service.spreadsheets()
        .values()
        .update(
            spreadsheetId=sheet_id,
            range=f"'{title}'!A{start_row}:{end}{end_row}",
            valueInputOption="USER_ENTERED",
            body={"values": matrix},
        )
        .execute()
    )


def _header_map(row):
    mapping = {}
    for index, cell in enumerate(row):
        key = ALIASES.get(str(cell or "").strip().lower())
        if key and key not in mapping:
            mapping[key] = index
    return mapping


def _looks_like_header(row):
    return "mobile" in _header_map(row) or "company_name" in _header_map(row) or "lead_number" in _header_map(row)


def _choice(choices, raw):
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    for value, label in choices:
        if text == value.lower() or text == label.lower():
            return value
    return ""


def _row_dict(row, mapping):
    data = {}
    for key, index in mapping.items():
        data[key] = row[index].strip() if index < len(row) and row[index] is not None else ""
    return data


def _hash(data):
    packed = "|".join(data.get(key, "") for key, _label in HEADER)
    return hashlib.sha256(packed.encode("utf-8")).hexdigest()


def _cells_for_lead(lead, mapping_keys):
    assigned = lead.assigned_to.name if lead.assigned_to_id else ""
    status = lead.get_status_display() if lead.status else ""
    source = dict(Lead.Source.choices).get(lead.source, lead.source or "")
    values = {
        "lead_number": lead.lead_number or "",
        "company_name": lead.company_name or "",
        "contact_person": lead.contact_person or "",
        "mobile": lead.mobile or "",
        "email": lead.email or "",
        "city": lead.city or "",
        "state": lead.state or "",
        "address": lead.address or "",
        "product_interest": lead.product_interest or "",
        "source": source,
        "status": status,
        "assigned_to": assigned,
        "notes": lead.notes or "",
        "heat": lead.get_heat_display() if lead.heat else "",
    }
    width = max(mapping_keys.values()) + 1 if mapping_keys else len(HEADER)
    row = [""] * width
    for key, index in mapping_keys.items():
        row[index] = values.get(key, "")
    return row


def _apply(lead, data, actor):
    name = (data.get("company_name") or data.get("contact_person") or "").strip()
    mobile = valid_mobile(data.get("mobile"))
    if name:
        lead.company_name = name
    if data.get("contact_person"):
        lead.contact_person = data["contact_person"].strip()
    elif name and not lead.contact_person:
        lead.contact_person = name
    if mobile:
        lead.mobile = mobile
        if not lead.whatsapp:
            lead.whatsapp = mobile
    for field in ("email", "city", "state", "address", "product_interest", "notes"):
        if data.get(field):
            setattr(lead, field, data[field].strip())
    source = _choice(Lead.Source.choices, data.get("source"))
    if source:
        lead.source = source
    status = _choice(Lead.Status.choices, data.get("status"))
    if status:
        lead.status = status
    heat = _choice(Lead.Heat.choices, data.get("heat"))
    if heat:
        lead.heat = heat
    assignee_name = (data.get("assigned_to") or "").strip()
    if assignee_name:
        user = User.objects.filter(name__iexact=assignee_name, is_active=True).first()
        if user:
            lead.assigned_to = user
            if not lead.assigned_at:
                lead.assigned_at = timezone.now()
    if not lead.created_by_id:
        lead.created_by = actor
    lead.save()


def _remember(lead, sheet_id, tab_name, row_number, digest):
    LeadSheetLink.objects.update_or_create(
        lead=lead,
        defaults={
            "sheet_id": sheet_id,
            "tab_name": tab_name,
            "row_number": row_number,
            "sheet_hash": digest,
            "app_updated_at": lead.updated_at,
        },
    )


def leads_tab(category_name):
    name = _text(category_name) or "Uncategorised"
    return f"Leads · {name}"[:100]


def _ready():
    if not getattr(settings, "GOOGLE_SHEET_ID", ""):
        return False
    if (os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip():
        return True
    key_path = getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", "")
    return bool(key_path and os.path.isfile(key_path))


def push_lead(lead):
    """Write one lead back to its sheet row after a save in SPARS."""
    if getattr(_local, "pulling", False) or not _ready() or lead.is_deleted:
        return None
    service, sheet_id, _email = _service()
    ensure_workbook(service, sheet_id)
    category_name = ""
    if lead.category_id:
        category_name = getattr(getattr(lead, "category", None), "name", "") or ""
        if not category_name:
            from .models import BusinessCategory

            category_name = BusinessCategory.objects.filter(pk=lead.category_id).values_list("name", flat=True).first() or ""
    title = leads_tab(category_name)
    _ensure_named(service, sheet_id, [title])
    rows = _read(service, sheet_id, title)
    if not rows or not _looks_like_header(rows[0]):
        _write_row(service, sheet_id, title, 1, [label for _key, label in HEADER])
        rows = [[label for _key, label in HEADER]]
    mapping = _header_map(rows[0]) or {key: index for index, (key, _label) in enumerate(HEADER)}
    link = LeadSheetLink.objects.filter(lead=lead, sheet_id=sheet_id).first()
    if link and link.tab_name and link.row_number:
        title = link.tab_name
        row_number = link.row_number
    else:
        row_number = max(len(rows) + 1, 2)
    values = _cells_for_lead(lead, mapping)
    _write_row(service, sheet_id, title, row_number, values)
    written = {key: values[index] if index < len(values) else "" for key, index in mapping.items()}
    _remember(lead, sheet_id, title, row_number, _hash({key: written.get(key, "") for key, _label in HEADER}))
    return row_number


def sync_sheet(actor=None):
    """Pull sheet rows into leads, then write newer SPARS edits back to those rows."""
    service, sheet_id, email = _service()
    ensure_workbook(service, sheet_id)
    titles = _lead_tab_titles(service, sheet_id)
    stats = {"created": 0, "updated": 0, "pushed": 0, "skipped": 0, "sheet": "Dashboard", "account": email}
    _local.pulling = True
    try:
        actor = actor or User.objects.filter(role="admin", is_active=True).order_by("id").first()
        for title in titles:
            _pull_lead_tab(service, sheet_id, title, actor, stats)
        stats["tabs"] = publish_category_leads(service, sheet_id)
    finally:
        _local.pulling = False
    other = publish_work_tabs(service, sheet_id)
    stats["tabs"].update(other)
    paint_workbook(service, sheet_id)
    return stats


def _lead_tab_titles(service, sheet_id):
    names = list(_sheet_ids(service, sheet_id))
    titles = [name for name in names if name == "Leads" or name.startswith("Leads · ")]
    return titles


def _pull_lead_tab(service, sheet_id, title, actor, stats):
    from .models import BusinessCategory

    rows = _read(service, sheet_id, title)
    if not rows:
        return
    if _looks_like_header(rows[0]):
        mapping = _header_map(rows[0])
        data_rows = list(enumerate(rows[1:], start=2))
    else:
        mapping = {key: index for index, (key, _label) in enumerate(HEADER)}
        data_rows = list(enumerate(rows, start=1))
    category = None
    if title.startswith("Leads · "):
        category = BusinessCategory.objects.filter(name__iexact=title.split("·", 1)[1].strip()).first()
    with transaction.atomic():
        for offset, row in data_rows:
            if not any(str(cell or "").strip() for cell in row):
                continue
            data = _row_dict(row, mapping)
            digest = _hash({key: data.get(key, "") for key, _label in HEADER})
            mobile = valid_mobile(data.get("mobile"))
            number = (data.get("lead_number") or "").strip()
            link = (
                LeadSheetLink.objects.filter(sheet_id=sheet_id, tab_name=title, row_number=offset)
                .select_related("lead")
                .first()
            )
            lead = link.lead if link else None
            if lead is None and number:
                lead = Lead.objects.filter(lead_number=number, is_deleted=False).first()
            if lead is None and mobile:
                lead = Lead.objects.filter(mobile=mobile, is_deleted=False).order_by("id").first()
            sheet_changed = not link or link.tab_name != title or link.sheet_hash != digest
            if lead and not sheet_changed:
                continue
            if lead is None:
                if not mobile or not (data.get("company_name") or data.get("contact_person")):
                    stats["skipped"] += 1
                    continue
                lead = Lead(
                    company_name=(data.get("company_name") or data.get("contact_person")).strip(),
                    contact_person=(data.get("contact_person") or data.get("company_name")).strip(),
                    mobile=mobile,
                    source=Lead.Source.OTHER,
                    category=category,
                )
                if number and not Lead.objects.filter(lead_number=number).exists():
                    lead.lead_number = number
                stats["created"] += 1
            else:
                stats["updated"] += 1
                if category and lead.category_id != category.id:
                    lead.category = category
            _apply(lead, data, actor)
            _remember(lead, sheet_id, title, offset, digest)


WORK_TABS = [
    "Dashboard",
    "Assignments",
    "Follow-ups",
    "Calls",
    "Quotations",
    "Dealers",
    "Payments",
    "Products",
    "Employees",
    "Attendance",
    "Leaves",
    "Tasks",
    "Team",
    "Price · Scooty",
    "Price · Cells",
    "Index",
]


def _sheet_ids(service, sheet_id):
    meta = service.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties").execute()
    return {item["properties"]["title"]: item["properties"]["sheetId"] for item in meta.get("sheets") or []}


def _ensure_named(service, sheet_id, names):
    existing = _sheet_ids(service, sheet_id)
    requests = [
        {"addSheet": {"properties": {"title": name, "gridProperties": {"rowCount": 2000, "columnCount": 16}}}}
        for name in names
        if name not in existing
    ]
    if requests:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()


def ensure_workbook(service, sheet_id):
    existing = _sheet_ids(service, sheet_id)
    requests = []
    if "Dashboard" not in existing and "Sheet1" in existing:
        requests.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": existing["Sheet1"], "title": "Dashboard"},
                    "fields": "title",
                }
            }
        )
    if requests:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()
    _ensure_named(service, sheet_id, WORK_TABS)


def _text(value):
    if value is None or value is False:
        return ""
    if value is True:
        return "Yes"
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return re.sub(r" {2,}", " ", text)


def _label(obj, field):
    getter = getattr(obj, f"get_{field}_display", None)
    if getter:
        return getter()
    return _text(getattr(obj, field, ""))


def _replace_tab(service, sheet_id, title, header, body):
    """Write the latest rows from the top. Rows already on the sheet are not cleared."""
    clean = [[_text(cell) for cell in row] for row in body]
    _write_rows(service, sheet_id, title, 1, [header, *clean] if clean else [header])
    return len(clean)


def _rgb(hex_color):
    hex_color = hex_color.lstrip("#")
    return {
        "red": int(hex_color[0:2], 16) / 255,
        "green": int(hex_color[2:4], 16) / 255,
        "blue": int(hex_color[4:6], 16) / 255,
    }


def _tint(hex_color, white=0.88):
    rgb = _rgb(hex_color)
    return {key: value * (1 - white) + white for key, value in rgb.items()}


TAB_COLORS = {
    "Dashboard": "#16324f",
    "Assignments": "#0f766e",
    "Follow-ups": "#0f766e",
    "Calls": "#2f6fed",
    "Quotations": "#b45309",
    "Dealers": "#15803d",
    "Payments": "#a16207",
    "Products": "#6d28d9",
    "Employees": "#1d4f92",
    "Attendance": "#0e7490",
    "Leaves": "#be123c",
    "Tasks": "#c2410c",
    "Team": "#16324f",
    "Index": "#475569",
}

CATEGORY_COLORS = {
    "scooter": "#2f6fed",
    "cells": "#059669",
    "cell": "#059669",
    "counselling": "#7c3aed",
    "counseling": "#7c3aed",
    "battery": "#d97706",
    "spare parts": "#475569",
    "uncategorised": "#64748b",
    "uncategorized": "#64748b",
}

DASH_SECTIONS = {
    "Leads by category": "#2f6fed",
    "Leads by status": "#0f766e",
    "Team workload": "#6d28d9",
    "Attendance today": "#15803d",
    "Quotations": "#b45309",
}

ASSIGN_SECTIONS = {
    "Who received leads": "#2f6fed",
    "Assigned by date": "#0f766e",
    "Leads added by category": "#6d28d9",
    "Added by date": "#b45309",
}

DASH_CATEGORY = {
    "Scooter": ("#dbeafe", "#1d4ed8"),
    "Cells": ("#d1fae5", "#047857"),
    "Counselling": ("#ede9fe", "#6d28d9"),
    "Battery": ("#ffedd5", "#c2410c"),
    "Spare Parts": ("#e2e8f0", "#334155"),
    "Uncategorised": ("#f1f5f9", "#475569"),
}

CHIP_COLORS = {
    "New": ("#dbeafe", "#1e3a8a"),
    "Contacted": ("#fef3c7", "#92400e"),
    "Interested": ("#d1fae5", "#065f46"),
    "Follow-up": ("#e0e7ff", "#3730a3"),
    "Negotiation": ("#ffedd5", "#9a3412"),
    "Converted / Won": ("#bbf7d0", "#14532d"),
    "Won": ("#bbf7d0", "#14532d"),
    "Lost": ("#fecaca", "#991b1b"),
    "Present": ("#dcfce7", "#166534"),
    "Absent": ("#fee2e2", "#991b1b"),
    "Half Day": ("#fef3c7", "#92400e"),
    "Leave": ("#ede9fe", "#6d28d9"),
    "Holiday": ("#e0f2fe", "#075985"),
    "Weekly Off": ("#f1f5f9", "#475569"),
    "Draft": ("#f1f5f9", "#334155"),
    "Sent": ("#dbeafe", "#1e3a8a"),
    "Accepted": ("#d1fae5", "#065f46"),
    "Tax Invoice": ("#bbf7d0", "#14532d"),
    "Expired": ("#ffedd5", "#9a3412"),
    "Cancelled": ("#fecaca", "#991b1b"),
    "Pending": ("#fef3c7", "#92400e"),
    "Manager Approved": ("#e0e7ff", "#3730a3"),
    "Approved": ("#d1fae5", "#065f46"),
    "Rejected": ("#fecaca", "#991b1b"),
    "Open": ("#dbeafe", "#1e3a8a"),
    "Done": ("#d1fae5", "#065f46"),
    "Yes": ("#dcfce7", "#166534"),
    "No": ("#fee2e2", "#991b1b"),
    "Lead": ("#dbeafe", "#1e3a8a"),
    "Call": ("#ccfbf1", "#115e59"),
    "Quotation": ("#ffedd5", "#9a3412"),
    "Payment": ("#fef9c3", "#854d0e"),
    "Attendance": ("#e0f2fe", "#075985"),
    "Task": ("#fae8ff", "#86198f"),
}

TABLE_WIDTH = {
    "Follow-ups": 7,
    "Calls": 8,
    "Quotations": 7,
    "Dealers": 9,
    "Payments": 8,
    "Products": 6,
    "Employees": 8,
    "Attendance": 8,
    "Leaves": 9,
    "Tasks": 7,
    "Team": 6,
    "Index": 5,
}

STATUS_COLUMN = {
    "Quotations": 3,
    "Attendance": 4,
    "Leaves": 7,
    "Tasks": 6,
}


def _tab_color(title):
    if title in TAB_COLORS:
        return TAB_COLORS[title]
    if title.startswith("Leads · "):
        return CATEGORY_COLORS.get(title.split("·", 1)[1].strip().lower(), "#1d4f92")
    if title == "Price · Scooty":
        return "#2f6fed"
    if title == "Price · Cells":
        return "#059669"
    palette = ["#1d4ed8", "#0f766e", "#7c3aed", "#b45309", "#be123c", "#0369a1", "#15803d", "#9333ea", "#0e7490", "#c2410c"]
    return palette[sum(ord(char) for char in title) % len(palette)]


def _table_width(title):
    if title.startswith("Leads · ") or title == "Leads":
        return len(HEADER)
    if title in TABLE_WIDTH:
        return TABLE_WIDTH[title]
    if title.startswith("Price · "):
        return 6
    if title in WORK_TABS:
        return 8
    return 6


def _a1(title, cells):
    return f"'{title.replace(chr(39), chr(39) * 2)}'!{cells}"


def _fill(sid, r1, r2, c1, c2, bg, bold=False, size=10, align="LEFT", color="#1e293b"):
    return {
        "repeatCell": {
            "range": {
                "sheetId": sid,
                "startRowIndex": r1,
                "endRowIndex": r2,
                "startColumnIndex": c1,
                "endColumnIndex": c2,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": _rgb(bg) if isinstance(bg, str) else bg,
                    "horizontalAlignment": align,
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "CLIP",
                    "textFormat": {
                        "bold": bold,
                        "fontSize": size,
                        "fontFamily": "Arial",
                        "foregroundColor": _rgb(color),
                    },
                }
            },
            "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,wrapStrategy,textFormat)",
        }
    }


def _chip_rule(sid, column, text, bg, fg):
    return {
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{
                    "sheetId": sid,
                    "startRowIndex": 1,
                    "endRowIndex": 1000,
                    "startColumnIndex": column,
                    "endColumnIndex": column + 1,
                }],
                "booleanRule": {
                    "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": text}]},
                    "format": {
                        "backgroundColor": _rgb(bg),
                        "textFormat": {"bold": True, "foregroundColor": _rgb(fg)},
                    },
                },
            },
            "index": 0,
        }
    }


def _paint_dashboard(requests, sid, rows):
    width = 6
    height = max(len(rows), 1)
    requests.append({
        "updateCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": max(height, 40), "startColumnIndex": 0, "endColumnIndex": width},
            "fields": "userEnteredFormat.backgroundColor",
        }
    })
    requests.append(_fill(sid, 0, 1, 0, width, "#16324f", bold=True, size=18, color="#ffffff"))
    requests.append({
        "mergeCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": width},
            "mergeType": "MERGE_ALL",
        }
    })
    requests.append({
        "updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 48},
            "fields": "pixelSize",
        }
    })
    if len(rows) > 1:
        requests.append(_fill(sid, 1, 2, 0, 2, "#e2e8f0", bold=True, size=10, color="#334155"))
    section = ""
    team_row = 0
    quote_row = 0
    for index, row in enumerate(rows):
        label = _text(row[0]) if row else ""
        if label in DASH_SECTIONS:
            section = label
            team_row = 0
            quote_row = 0
            requests.append(_fill(sid, index, index + 1, 0, width, DASH_SECTIONS[label], bold=True, size=11, color="#ffffff"))
            continue
        if not label:
            section = ""
            continue
        if section == "Leads by category":
            bg, fg = DASH_CATEGORY.get(label, ("#f8fafc", "#1e293b"))
            requests.append(_fill(sid, index, index + 1, 0, width, bg, size=10, align="CENTER"))
            requests.append(_fill(sid, index, index + 1, 0, 1, bg, bold=True, size=10, color=fg))
        elif section == "Leads by status":
            bg, fg = CHIP_COLORS.get(label, ("#f8fafc", "#1e293b"))
            requests.append(_fill(sid, index, index + 1, 0, 2, bg, bold=True, size=10, color=fg))
        elif section == "Team workload":
            bg = "#f5f3ff" if team_row % 2 == 0 else "#ffffff"
            team_row += 1
            requests.append(_fill(sid, index, index + 1, 0, width, bg, size=10, align="CENTER"))
            requests.append(_fill(sid, index, index + 1, 0, 1, bg, bold=True, size=10, color="#5b21b6"))
        elif section == "Attendance today":
            bg, fg = CHIP_COLORS.get(label, ("#f0fdf4", "#166534"))
            requests.append(_fill(sid, index, index + 1, 0, 2, bg, bold=True, size=10, color=fg))
        elif section == "Quotations":
            bg = "#fff7ed" if quote_row % 2 == 0 else "#ffffff"
            quote_row += 1
            tone = CHIP_COLORS.get(label)
            requests.append(_fill(sid, index, index + 1, 0, 3, bg, size=10, align="CENTER", color="#9a3412"))
            if tone:
                requests.append(_fill(sid, index, index + 1, 0, 1, tone[0], bold=True, size=10, color=tone[1]))
    for start, end, size in ((0, 1, 220), (1, width, 120)):
        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": start, "endIndex": end},
                "properties": {"pixelSize": size},
                "fields": "pixelSize",
            }
        })


def _row_cell(row, index):
    return _text(row[index]) if row and index < len(row) else ""


def _paint_assignments(requests, sid, rows):
    width = 4
    height = max(len(rows), 1)
    requests.append({
        "updateCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": max(height, 8), "startColumnIndex": 0, "endColumnIndex": width},
            "fields": "userEnteredFormat.backgroundColor",
        }
    })
    requests.append(_fill(sid, 0, 1, 0, width, "#0f766e", bold=True, size=18, color="#ffffff"))
    requests.append({
        "mergeCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": width},
            "mergeType": "MERGE_ALL",
        }
    })
    requests.append({
        "updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 48},
            "fields": "pixelSize",
        }
    })
    if len(rows) > 1:
        requests.append(_fill(sid, 1, 2, 0, 2, "#ccfbf1", bold=True, size=10, color="#115e59"))
    section = ""
    stripe = 0
    for index, row in enumerate(rows):
        label = _row_cell(row, 0)
        if label in ASSIGN_SECTIONS:
            section = label
            stripe = 0
            requests.append(_fill(sid, index, index + 1, 0, width, ASSIGN_SECTIONS[label], bold=True, size=11, color="#ffffff"))
            continue
        if not label:
            section = ""
            continue
        bg = "#f8fafc" if stripe % 2 == 0 else "#ffffff"
        stripe += 1
        if section == "Who received leads":
            requests.append(_fill(sid, index, index + 1, 0, width, bg, size=10, align="CENTER"))
            requests.append(_fill(sid, index, index + 1, 0, 1, bg, bold=True, size=10, color="#1d4ed8"))
        elif section == "Assigned by date":
            requests.append(_fill(sid, index, index + 1, 0, width, bg, size=10, align="CENTER"))
            tone = DASH_CATEGORY.get(_row_cell(row, 2))
            if tone:
                requests.append(_fill(sid, index, index + 1, 2, 3, tone[0], bold=True, size=10, color=tone[1]))
        elif section == "Leads added by category":
            tone = DASH_CATEGORY.get(label, ("#f5f3ff", "#5b21b6"))
            requests.append(_fill(sid, index, index + 1, 0, width, tone[0], size=10, align="CENTER"))
            requests.append(_fill(sid, index, index + 1, 0, 1, tone[0], bold=True, size=10, color=tone[1]))
        elif section == "Added by date":
            requests.append(_fill(sid, index, index + 1, 0, width, "#fff7ed" if stripe % 2 == 0 else "#ffffff", size=10, align="CENTER", color="#9a3412"))
            tone = DASH_CATEGORY.get(_row_cell(row, 1))
            if tone:
                requests.append(_fill(sid, index, index + 1, 1, 2, tone[0], bold=True, size=10, color=tone[1]))
    for start, end, size in ((0, 1, 160), (1, 3, 180), (3, 4, 110)):
        requests.append({
            "updateDimensionProperties": {
                "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": start, "endIndex": end},
                "properties": {"pixelSize": size},
                "fields": "pixelSize",
            }
        })


def _paint_table(requests, sid, title, last_row):
    color = _tab_color(title)
    cols = _table_width(title)
    height = max(last_row, 1)
    requests.append({
        "updateCells": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": max(height + 5, 8), "startColumnIndex": 0, "endColumnIndex": cols},
            "fields": "userEnteredFormat.backgroundColor",
        }
    })
    if height > 1:
        requests.append({
            "addBanding": {
                "bandedRange": {
                    "range": {
                        "sheetId": sid,
                        "startRowIndex": 0,
                        "endRowIndex": height,
                        "startColumnIndex": 0,
                        "endColumnIndex": cols,
                    },
                    "rowProperties": {
                        "headerColor": _rgb(color),
                        "firstBandColor": _tint(color),
                        "secondBandColor": {"red": 1, "green": 1, "blue": 1},
                    },
                }
            }
        })
    requests.append(_fill(sid, 0, 1, 0, cols, color, bold=True, size=11, align="CENTER", color="#ffffff"))
    requests.append({
        "updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 34},
            "fields": "pixelSize",
        }
    })
    requests.append({
        "repeatCell": {
            "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": max(height, 2), "startColumnIndex": 0, "endColumnIndex": cols},
            "cell": {
                "userEnteredFormat": {
                    "verticalAlignment": "MIDDLE",
                    "wrapStrategy": "CLIP",
                    "textFormat": {"fontSize": 10, "fontFamily": "Arial", "foregroundColor": _rgb("#1e293b")},
                }
            },
            "fields": "userEnteredFormat(verticalAlignment,wrapStrategy,textFormat)",
        }
    })
    chip_columns = []
    if title.startswith("Leads"):
        chip_columns.append((10, ("New", "Contacted", "Interested", "Follow-up", "Negotiation", "Converted / Won", "Lost")))
    elif title in STATUS_COLUMN:
        chip_columns.append((STATUS_COLUMN[title], tuple(CHIP_COLORS)))
    elif title not in WORK_TABS:
        chip_columns.append((1, ("Lead", "Follow-up", "Call", "Quotation", "Payment", "Attendance", "Leave", "Task")))
        chip_columns.append((4, ("Open", "Done", "New", "Contacted", "Interested", "Converted / Won", "Lost", "Present", "Absent", "Pending", "Approved", "Rejected")))
    for column, names in chip_columns:
        for text in names:
            bg, fg = CHIP_COLORS[text]
            requests.append(_chip_rule(sid, column, text, bg, fg))
    wide = 150 if title.startswith("Leads") else 140
    requests.append({
        "updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0, "endIndex": cols},
            "properties": {"pixelSize": wide},
            "fields": "pixelSize",
        }
    })


def paint_workbook(service, sheet_id):
    """Colour tabs, headers, and status chips. Values stay as they are."""
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id,
        fields="sheets(properties(sheetId,title),conditionalFormats,bandedRanges,merges)",
    ).execute()
    sheets = meta.get("sheets") or []
    titles = [item["properties"]["title"] for item in sheets]
    ranges = [
        _a1(title, "A1:F1000" if title in ("Dashboard", "Assignments") else "A:A")
        for title in titles
    ]
    loaded = []
    if ranges:
        loaded = (
            service.spreadsheets()
            .values()
            .batchGet(spreadsheetId=sheet_id, ranges=ranges)
            .execute()
            .get("valueRanges")
            or []
        )
    requests = []
    for item, values in zip(sheets, loaded):
        props = item["properties"]
        sid = props["sheetId"]
        title = props["title"]
        rows = values.get("values") or []
        for band in item.get("bandedRanges") or []:
            requests.append({"deleteBanding": {"bandedRangeId": band["bandedRangeId"]}})
        for index in range(len(item.get("conditionalFormats") or []) - 1, -1, -1):
            requests.append({"deleteConditionalFormatRule": {"sheetId": sid, "index": index}})
        for merge in item.get("merges") or []:
            requests.append({"unmergeCells": {"range": merge}})
        requests.append({
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sid,
                    "tabColor": _rgb(_tab_color(title)),
                    "gridProperties": {"frozenRowCount": 1},
                },
                "fields": "tabColor,gridProperties.frozenRowCount",
            }
        })
        if title == "Dashboard":
            _paint_dashboard(requests, sid, rows)
        elif title == "Assignments":
            _paint_assignments(requests, sid, rows)
        else:
            _paint_table(requests, sid, title, len(rows))
    for start in range(0, len(requests), 80):
        service.spreadsheets().batchUpdate(
            spreadsheetId=sheet_id,
            body={"requests": requests[start:start + 80]},
        ).execute()
    return len(sheets)


def publish_category_leads(service, sheet_id):
    """Update each lead on its current row. Existing sheet rows are kept."""
    from .models import BusinessCategory

    categories = list(BusinessCategory.objects.filter(is_active=True).order_by("sort_order", "name"))
    known = {category.id: category.name for category in categories}
    leads = list(Lead.objects.filter(is_deleted=False).select_related("assigned_to", "category").order_by("id"))
    titles = [leads_tab(category.name) for category in categories]
    if any(lead.category_id not in known for lead in leads):
        titles.append(leads_tab("Uncategorised"))
    _ensure_named(service, sheet_id, titles)
    header = [label for _key, label in HEADER]
    mapping = {key: index for index, (key, _label) in enumerate(HEADER)}
    caches = {}

    def sheet_rows(title):
        if title not in caches:
            _ensure_named(service, sheet_id, [title])
            rows = _read(service, sheet_id, title)
            if not rows or not _looks_like_header(rows[0]):
                _write_row(service, sheet_id, title, 1, header)
                rows = [header]
            caches[title] = rows
        return caches[title]

    links = {link.lead_id: link for link in LeadSheetLink.objects.filter(sheet_id=sheet_id, lead__in=leads)}
    updates = []
    remembered = []
    counts = {}
    end_col = _col(len(HEADER) - 1)
    for lead in leads:
        link = links.get(lead.id)
        if link and link.tab_name and link.row_number:
            title = link.tab_name
            row_number = link.row_number
            sheet_rows(title)
        else:
            title = leads_tab(known.get(lead.category_id, "Uncategorised"))
            rows = sheet_rows(title)
            number_col = mapping["lead_number"]
            row_number = None
            for index, row in enumerate(rows[1:], start=2):
                if number_col < len(row) and _text(row[number_col]) == _text(lead.lead_number):
                    row_number = index
                    break
            if row_number is None:
                row_number = len(rows) + 1
                rows.append([""] * len(HEADER))
        values = [_text(cell) for cell in _cells_for_lead(lead, mapping)]
        updates.append({"range": _a1(title, f"A{row_number}:{end_col}{row_number}"), "values": [values]})
        remembered.append((lead, title, row_number, {key: values[col] if col < len(values) else "" for key, col in mapping.items()}))
        counts[title] = counts.get(title, 0) + 1
    if updates:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=sheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": updates},
        ).execute()
    for lead, title, row_number, written in remembered:
        _remember(lead, sheet_id, title, row_number, _hash(written))
    return counts


def _local_day(value):
    if not value:
        return None
    return timezone.localtime(value).date()


def _show_day(day):
    if not day:
        return "Not dated"
    return day.strftime("%d %b %Y")


def _person_label(user, folded):
    if user is None:
        return "Unassigned"
    duplicated = len(folded.get(_text(user.name).lower(), [])) > 1
    return _sheet_title(user.name, user.employee_id, user.id, duplicated)


def publish_assignments(service, sheet_id):
    """Who received how many leads on which date, and how many were added in each category."""
    from collections import defaultdict

    from .models import BusinessCategory

    _ensure_named(service, sheet_id, ["Assignments"])
    refreshed = timezone.localtime().strftime("%d %b %Y, %H:%M")
    people = list(User.objects.exclude(role="dealer"))
    folded = {}
    for user in people:
        folded.setdefault(_text(user.name).lower(), []).append(user)
    leads = Lead.objects.filter(is_deleted=False).select_related("assigned_to", "category")
    who_total = defaultdict(int)
    who_last = {}
    by_assign = defaultdict(int)
    cat_total = defaultdict(int)
    cat_last = {}
    by_added = defaultdict(int)
    for lead in leads:
        category = lead.category.name if lead.category_id else "Uncategorised"
        added_on = _local_day(lead.created_at)
        cat_total[category] += 1
        if added_on and (category not in cat_last or added_on > cat_last[category]):
            cat_last[category] = added_on
        by_added[(added_on, category)] += 1
        person = _person_label(lead.assigned_to, folded)
        if lead.assigned_to_id:
            given_on = _local_day(lead.assigned_at)
            who_total[person] += 1
            if given_on and (person not in who_last or given_on > who_last[person]):
                who_last[person] = given_on
            by_assign[(given_on, person, category)] += 1
        else:
            who_total[person] += 1
    category_order = [row.name for row in BusinessCategory.objects.filter(is_active=True).order_by("sort_order", "name")]
    for name in list(cat_total):
        if name not in category_order:
            category_order.append(name)
    body = [
        ["Lead assignments", "", "", ""],
        ["Refreshed", refreshed, "", ""],
        ["", "", "", ""],
        ["Who received leads", "Total", "Last assigned", ""],
    ]
    for person, total in sorted(who_total.items(), key=lambda item: (-item[1], item[0])):
        body.append([person, total, _show_day(who_last.get(person)) if who_last.get(person) else "", ""])
    body.extend([["", "", "", ""], ["Assigned by date", "Assigned To", "Category", "Leads"]])
    assign_rows = sorted(
        by_assign.items(),
        key=lambda item: (item[0][0] is None, -(item[0][0].toordinal()) if item[0][0] else 0, item[0][1], item[0][2]),
    )
    for (day, person, category), total in assign_rows:
        body.append([_show_day(day), person, category, total])
    body.extend([["", "", "", ""], ["Leads added by category", "Total", "Last added", ""]])
    for name in category_order:
        if name not in cat_total:
            body.append([name, 0, "", ""])
            continue
        body.append([name, cat_total[name], _show_day(cat_last.get(name)) if cat_last.get(name) else "", ""])
    body.extend([["", "", "", ""], ["Added by date", "Category", "Leads", ""]])
    added_rows = sorted(
        by_added.items(),
        key=lambda item: (
            item[0][0] is None,
            -(item[0][0].toordinal()) if item[0][0] else 0,
            category_order.index(item[0][1]) if item[0][1] in category_order else 99,
        ),
    )
    for (day, category), total in added_rows:
        body.append([_show_day(day), category, total, ""])
    _write_rows(service, sheet_id, "Assignments", 1, [[_text(cell) for cell in row] for row in body])
    existing = _sheet_ids(service, sheet_id)
    moves = []
    if "Dashboard" in existing:
        moves.append({"updateSheetProperties": {"properties": {"sheetId": existing["Dashboard"], "index": 0}, "fields": "index"}})
    if "Assignments" in existing:
        moves.append({"updateSheetProperties": {"properties": {"sheetId": existing["Assignments"], "index": 1}, "fields": "index"}})
    if moves:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": moves}).execute()
    return len(body)


def publish_dashboard(service, sheet_id):
    from django.db.models import Sum

    from attendance.models import Attendance
    from invoices.models import ProformaInvoice

    from .models import BusinessCategory, LeadCall

    today = timezone.localdate()
    refreshed = timezone.localtime().strftime("%d %b %Y, %H:%M")
    body = [
        ["SPARS Dashboard", ""],
        ["Refreshed", refreshed],
        ["", ""],
        ["Leads by category", "Total", "New", "In progress", "Won", "Lost"],
    ]
    leads = Lead.objects.filter(is_deleted=False)
    categories = list(BusinessCategory.objects.filter(is_active=True).order_by("sort_order", "name"))
    for category in categories:
        rows = leads.filter(category=category)
        total = rows.count()
        won = rows.filter(status="won").count()
        lost = rows.filter(status="lost").count()
        new = rows.filter(status="new").count()
        body.append([category.name, total, new, total - new - won - lost, won, lost])
    other = leads.filter(category__isnull=True)
    if other.exists():
        total = other.count()
        won = other.filter(status="won").count()
        lost = other.filter(status="lost").count()
        new = other.filter(status="new").count()
        body.append(["Uncategorised", total, new, total - new - won - lost, won, lost])
    body.append(["", ""])
    body.append(["Leads by status", "Count"])
    for value, label in Lead.Status.choices:
        body.append([label, leads.filter(status=value).count()])
    body.append(["", ""])
    body.append(["Team workload", "Role", "Leads", "Calls", "Connected", "Won"])
    people = User.objects.exclude(role="dealer").filter(is_active=True).order_by("name")
    for user in people:
        owned = leads.filter(assigned_to=user)
        calls = LeadCall.objects.filter(employee=user)
        body.append(
            [
                user.name,
                user.get_role_display(),
                owned.count(),
                calls.count(),
                calls.filter(outcome__in=["connected", "interested"]).count(),
                owned.filter(status="won").count(),
            ]
        )
    present = Attendance.objects.filter(date=today, status="present").count()
    absent = Attendance.objects.filter(date=today, status="absent").count()
    checked_in = Attendance.objects.filter(date=today, check_in__isnull=False).count()
    body.extend(
        [
            ["", ""],
            ["Attendance today", "Count"],
            ["Present", present],
            ["Absent", absent],
            ["Checked in", checked_in],
            ["", ""],
            ["Quotations", "Count", "Amount"],
        ]
    )
    for value, label in ProformaInvoice.Status.choices:
        chunk = ProformaInvoice.objects.filter(status=value)
        body.append([label, chunk.count(), chunk.aggregate(total=Sum("grand_total"))["total"] or 0])
    _write_rows(service, sheet_id, "Dashboard", 1, [[_text(cell) for cell in row] for row in body])
    existing = _sheet_ids(service, sheet_id)
    if "Dashboard" in existing:
        service.spreadsheets().batchUpdate(
            spreadsheetId=sheet_id,
            body={"requests": [{"updateSheetProperties": {"properties": {"sheetId": existing["Dashboard"], "index": 0}, "fields": "index"}}]},
        ).execute()
    return len(body)


def publish_work_tabs(service, sheet_id):
    from datetime import timedelta

    from attendance.models import Attendance
    from customers.models import Customer
    from invoices.models import ProformaInvoice
    from products.models import Product

    from .models import EmployeeProfile, LeadCall, LeadFollowUp, LeaveRequest, Payment, WorkTask

    ensure_workbook(service, sheet_id)
    counts = {}
    since = timezone.localdate() - timedelta(days=90)

    followups = LeadFollowUp.objects.select_related("lead", "assigned_to").order_by("-due_at")[:1000]
    counts["Follow-ups"] = _replace_tab(
        service,
        sheet_id,
        "Follow-ups",
        ["Lead Number", "Company", "Due", "Done", "Assigned To", "Notes", "Outcome"],
        [
            [
                row.lead.lead_number,
                row.lead.company_name,
                _text(row.due_at),
                "Yes" if row.is_done else "No",
                row.assigned_to.name if row.assigned_to_id else "",
                row.notes,
                row.outcome,
            ]
            for row in followups
        ],
    )

    calls = LeadCall.objects.select_related("lead", "employee").order_by("-called_at")[:1000]
    counts["Calls"] = _replace_tab(
        service,
        sheet_id,
        "Calls",
        ["When", "Lead Number", "Company", "Employee", "Type", "Outcome", "Duration Seconds", "Notes"],
        [
            [
                _text(row.called_at),
                row.lead.lead_number,
                row.lead.company_name,
                row.employee.name,
                _label(row, "call_type"),
                _label(row, "outcome"),
                "" if row.duration_seconds is None else row.duration_seconds,
                row.notes,
            ]
            for row in calls
        ],
    )

    quotes = ProformaInvoice.objects.select_related("customer", "created_by").order_by("-pi_date", "-id")[:1000]
    counts["Quotations"] = _replace_tab(
        service,
        sheet_id,
        "Quotations",
        ["PI Number", "Date", "Customer", "Status", "Grand Total", "Tax Invoice", "Created By"],
        [
            [
                row.pi_number,
                _text(row.pi_date),
                row.customer.company_name or row.customer.customer_name,
                _label(row, "status"),
                _text(row.grand_total),
                row.tax_invoice_number or "",
                row.created_by.name if row.created_by_id else "",
            ]
            for row in quotes
        ],
    )

    dealers = Customer.objects.select_related("assigned_to").order_by("company_name", "customer_name")[:1000]
    counts["Dealers"] = _replace_tab(
        service,
        sheet_id,
        "Dealers",
        ["Name", "Company", "Type", "Mobile", "City", "State", "GST", "Assigned To", "Active"],
        [
            [
                row.customer_name,
                row.company_name,
                _label(row, "party_type"),
                row.mobile,
                row.city,
                row.state,
                row.gst_no,
                row.assigned_to.name if row.assigned_to_id else "",
                "Yes" if row.is_active else "No",
            ]
            for row in dealers
        ],
    )

    payments = Payment.objects.select_related("customer", "invoice", "received_by").order_by("-received_on")[:1000]
    counts["Payments"] = _replace_tab(
        service,
        sheet_id,
        "Payments",
        ["Receipt", "Date", "Customer", "PI Number", "Amount", "Mode", "Kind", "Received By"],
        [
            [
                row.receipt_number,
                _text(row.received_on),
                row.customer.company_name or row.customer.customer_name,
                row.invoice.pi_number if row.invoice_id else "",
                _text(row.amount),
                _label(row, "mode"),
                _label(row, "kind"),
                row.received_by.name if row.received_by_id else "",
            ]
            for row in payments
        ],
    )

    products = Product.objects.select_related("category").order_by("product_name")[:1000]
    counts["Products"] = _replace_tab(
        service,
        sheet_id,
        "Products",
        ["Code", "Name", "Category", "Unit", "GST %", "Price"],
        [
            [row.product_code, row.product_name, row.category.name if row.category_id else "", row.unit, _text(row.gst), _text(row.price)]
            for row in products
        ],
    )

    people = EmployeeProfile.objects.select_related("user", "department").order_by("user__name")
    counts["Employees"] = _replace_tab(
        service,
        sheet_id,
        "Employees",
        ["Employee ID", "Name", "Role", "Department", "Designation", "Mobile", "Joining Date", "Active"],
        [
            [
                row.user.employee_id or "",
                row.user.name,
                row.user.get_role_display(),
                row.department.name if row.department_id else "",
                row.designation,
                row.user.mobile,
                _text(row.joining_date),
                "Yes" if row.user.is_active else "No",
            ]
            for row in people
        ],
    )

    attendance = (
        Attendance.objects.select_related("user")
        .filter(date__gte=since)
        .order_by("-date", "user__name")[:2000]
    )
    counts["Attendance"] = _replace_tab(
        service,
        sheet_id,
        "Attendance",
        ["Date", "Employee ID", "Name", "Role", "Status", "Check In", "Check Out", "Working Minutes"],
        [
            [
                _text(row.date),
                row.user.employee_id or "",
                row.user.name,
                row.user.get_role_display(),
                _label(row, "status"),
                _text(row.check_in),
                _text(row.check_out),
                row.working_minutes,
            ]
            for row in attendance
        ],
    )

    leaves = LeaveRequest.objects.select_related("user").order_by("-start_date")[:1000]
    counts["Leaves"] = _replace_tab(
        service,
        sheet_id,
        "Leaves",
        ["Request", "Employee", "Role", "Type", "From", "To", "Days", "Status", "Reason"],
        [
            [
                row.request_number,
                row.user.name,
                row.user.get_role_display(),
                _label(row, "kind"),
                _text(row.start_date),
                _text(row.end_date),
                _text(row.days),
                _label(row, "status"),
                row.reason,
            ]
            for row in leaves
        ],
    )

    tasks = WorkTask.objects.select_related("assigned_to", "assigned_by").order_by("due_date")[:1000]
    counts["Tasks"] = _replace_tab(
        service,
        sheet_id,
        "Tasks",
        ["Task", "Title", "Assigned To", "Assigned By", "Due", "Priority", "Status"],
        [
            [
                row.task_number,
                row.title,
                row.assigned_to.name,
                row.assigned_by.name if row.assigned_by_id else "",
                _text(row.due_date),
                _label(row, "priority"),
                _label(row, "status"),
            ]
            for row in tasks
        ],
    )

    team = User.objects.exclude(role="dealer").order_by("name")
    counts["Team"] = _replace_tab(
        service,
        sheet_id,
        "Team",
        ["Employee ID", "Name", "Role", "Mobile", "Email", "Active"],
        [
            [row.employee_id or "", row.name, row.get_role_display(), row.mobile, row.email, "Yes" if row.is_active else "No"]
            for row in team
        ],
    )
    counts.update(publish_person_tabs(service, sheet_id, team))
    counts["Dashboard"] = publish_dashboard(service, sheet_id)
    counts["Assignments"] = publish_assignments(service, sheet_id)
    return counts


def _sheet_title(name, employee_id, user_id, duplicated):
    base = re.sub(r"[\[\]:*?/\\]", " ", _text(name) or "User")
    base = re.sub(r" {2,}", " ", base).strip() or "User"
    if duplicated:
        suffix = _text(employee_id) or str(user_id)
        base = f"{base} ({suffix})"
    return base[:100]


def _person_rows(user, buckets):
    rows = []
    for lead in buckets["leads"].get(user.id, []):
        rows.append([lead.created_at, "Lead", lead.lead_number, lead.company_name, lead.get_status_display(), lead.mobile])
    for item in buckets["followups"].get(user.id, []):
        rows.append([item.due_at, "Follow-up", item.lead.lead_number, item.lead.company_name, "Done" if item.is_done else "Open", item.notes])
    for item in buckets["calls"].get(user.id, []):
        rows.append([item.called_at, "Call", item.lead.lead_number, item.lead.company_name, item.get_outcome_display(), item.notes])
    for item in buckets["quotes"].get(user.id, []):
        who = item.customer.company_name or item.customer.customer_name
        rows.append([item.pi_date, "Quotation", item.pi_number, who, item.get_status_display(), item.grand_total])
    for item in buckets["payments"].get(user.id, []):
        who = item.customer.company_name or item.customer.customer_name
        rows.append([item.received_on, "Payment", item.receipt_number, who, item.get_mode_display(), item.amount])
    for item in buckets["attendance"].get(user.id, []):
        rows.append([item.date, "Attendance", item.user.employee_id or "", item.user.name, item.get_status_display(), item.check_in or ""])
    for item in buckets["leaves"].get(user.id, []):
        rows.append([item.start_date, "Leave", item.request_number, item.user.name, item.get_status_display(), item.reason])
    for item in buckets["tasks"].get(user.id, []):
        rows.append([item.due_date, "Task", item.task_number, item.title, item.get_status_display(), item.priority])
    rows.sort(key=lambda row: _text(row[0]), reverse=True)
    return rows


def _group(rows, key):
    grouped = {}
    for row in rows:
        grouped.setdefault(key(row), []).append(row)
    return grouped


def publish_person_tabs(service, sheet_id, team):
    """One clean tab per staff login. Each lead, call, or task appears on only one person."""
    from datetime import timedelta

    from attendance.models import Attendance
    from invoices.models import ProformaInvoice

    from .models import Lead, LeadCall, LeadFollowUp, LeaveRequest, Payment, WorkTask

    people = list(team)
    folded = {}
    for user in people:
        folded.setdefault(_text(user.name).lower(), []).append(user)
    titles = {}
    for user in people:
        titles[user.id] = _sheet_title(user.name, user.employee_id, user.id, len(folded.get(_text(user.name).lower(), [])) > 1)

    existing = _sheet_ids(service, sheet_id)
    requests = []
    for title in titles.values():
        if title not in existing:
            requests.append({"addSheet": {"properties": {"title": title, "gridProperties": {"rowCount": 1000, "columnCount": 8}}}})
    if requests:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()

    since = timezone.localdate() - timedelta(days=90)
    user_ids = [user.id for user in people]
    buckets = {
        "leads": _group(
            Lead.objects.filter(is_deleted=False, assigned_to_id__in=user_ids).only(
                "created_at", "lead_number", "company_name", "status", "mobile", "assigned_to_id"
            ),
            lambda row: row.assigned_to_id,
        ),
        "followups": _group(
            LeadFollowUp.objects.filter(assigned_to_id__in=user_ids).select_related("lead"),
            lambda row: row.assigned_to_id,
        ),
        "calls": _group(
            LeadCall.objects.filter(employee_id__in=user_ids).select_related("lead"),
            lambda row: row.employee_id,
        ),
        "quotes": _group(
            ProformaInvoice.objects.filter(created_by_id__in=user_ids).select_related("customer"),
            lambda row: row.created_by_id,
        ),
        "payments": _group(
            Payment.objects.filter(received_by_id__in=user_ids).select_related("customer"),
            lambda row: row.received_by_id,
        ),
        "attendance": _group(
            Attendance.objects.filter(user_id__in=user_ids, date__gte=since).select_related("user"),
            lambda row: row.user_id,
        ),
        "leaves": _group(LeaveRequest.objects.filter(user_id__in=user_ids).select_related("user"), lambda row: row.user_id),
        "tasks": _group(WorkTask.objects.filter(assigned_to_id__in=user_ids), lambda row: row.assigned_to_id),
    }

    header = ["Date", "Work", "Ref", "With", "Status", "Detail"]
    counts = {}
    index_rows = []
    for user in people:
        title = titles[user.id]
        count = _replace_tab(service, sheet_id, title, header, _person_rows(user, buckets))
        counts[title] = count
        index_rows.append([user.employee_id or "", user.name, user.get_role_display(), "Yes" if user.is_active else "No", title])
    _replace_tab(
        service,
        sheet_id,
        "Index",
        ["Employee ID", "Name", "Role", "Active", "Sheet"],
        index_rows,
    )
    return counts


PRICE_HEADER = ["Date", "Code", "Product", "GST %", "Price", "Full Price"]
PRICE_TABS = {"Scooty": "Price · Scooty", "Cells": "Price · Cells"}


def _price_values(item):
    code = str(item["code"] or "")
    if code.isdigit() and code.startswith("0"):
        code = "'" + code
    return [item["date"], code, item["product"], item["gst"], item["price"], item["full_price"]]


def read_price_history():
    """Read saved Scooty and Cells prices. Does not remove any row."""
    service, sheet_id, _email = _service()
    found = {}
    for name, title in PRICE_TABS.items():
        try:
            rows = _read(service, sheet_id, title)
        except Exception:
            rows = []
        items = []
        for row in rows[1:]:
            if not any(_text(cell) for cell in row):
                continue
            items.append(
                {
                    "date": _text(row[0]) if len(row) > 0 else "",
                    "code": _text(row[1]) if len(row) > 1 else "",
                    "product": _text(row[2]) if len(row) > 2 else "",
                    "gst": _text(row[3]) if len(row) > 3 else "",
                    "price": _text(row[4]) if len(row) > 4 else "",
                    "full_price": _text(row[5]) if len(row) > 5 else "",
                }
            )
        found[name] = list(reversed(items))
    return found


def publish_today_prices():
    """Save today's price only where it changed. Older dates stay on the sheet."""
    from decimal import Decimal

    from products.catalog import capture_changed_prices, price_bucket

    changed = capture_changed_prices()
    today = timezone.localdate().strftime("%d %b %Y")
    saved = {name: {"added": 0, "updated": 0} for name in PRICE_TABS}
    for product, status in changed:
        bucket = price_bucket(product.category.name if product.category_id else "")
        if bucket not in saved:
            continue
        saved[bucket][status] = saved[bucket].get(status, 0) + 1
        price = Decimal(product.price or 0)
        gst = Decimal(product.gst or 0)
        full = (price * (Decimal("1") + gst / Decimal("100"))).quantize(Decimal("0.01"))
        item = {
            "date": today,
            "code": product.product_code,
            "product": product.product_name,
            "gst": f"{gst:.2f}",
            "price": f"{price:.2f}",
            "full_price": f"{full:.2f}",
        }
        try:
            _write_price_row(bucket, item)
        except SheetError:
            continue
    return {"date": today, "saved": saved}


def _price_day(value):
    from datetime import datetime

    text = _text(value)
    for fmt in ("%d %b %Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise SheetError("Use a date like 18 Dec 2026.")


def save_price_entry(sheet_name, day, code, product, gst, price):
    """Update one dated price from the website. Other dates on the sheet stay."""
    from decimal import Decimal, InvalidOperation

    from products.catalog import price_bucket
    from products.models import Product

    name = _text(sheet_name)
    if name not in PRICE_TABS:
        raise SheetError("Choose Scooty or Cells.")
    parsed = _price_day(day)
    label = parsed.strftime("%d %b %Y")
    code = _text(code)
    if not code:
        raise SheetError("Product code is required.")
    from products.catalog import product_for_code

    product_row = product_for_code(code, product)
    if product_row:
        product_row = Product.objects.filter(pk=product_row.pk).select_related("category").first()
    if not product_row:
        raise SheetError("This product code is not on the price list.")
    bucket = price_bucket(product_row.category.name if product_row.category_id else "")
    if bucket != name:
        raise SheetError("This product belongs on the other price sheet.")
    try:
        gst_n = Decimal(str(gst if gst not in (None, "") else 0))
        price_n = Decimal(str(price if price not in (None, "") else 0))
    except InvalidOperation as exc:
        raise SheetError("Enter a valid price.") from exc
    if price_n < 0 or gst_n < 0:
        raise SheetError("Price cannot be negative.")
    full = (price_n * (Decimal("1") + gst_n / Decimal("100"))).quantize(Decimal("0.01"))
    item = {
        "date": label,
        "code": code,
        "product": _text(product) or product_row.product_name,
        "gst": f"{gst_n:.2f}",
        "price": f"{price_n:.2f}",
        "full_price": f"{full:.2f}",
    }
    if parsed == timezone.localdate():
        product_row.price = price_n
        product_row.gst = gst_n
        product_row.save(update_fields=["price", "gst"])
    from products.catalog import remember_price

    status = remember_price(product_row, parsed, price_n, gst_n)
    item["status"] = status
    if status == "same":
        return item
    try:
        _write_price_row(name, item)
    except SheetError:
        item["sheet"] = "skipped"
    return item


def _write_price_row(sheet_name, item):
    """Add or update one dated price row. Other dates stay on the sheet."""
    service, sheet_id, _email = _service()
    title = PRICE_TABS[sheet_name]
    _ensure_named(service, sheet_id, [title])
    existing = _read(service, sheet_id, title)
    if not existing or _text(existing[0][0] if existing[0] else "") != "Date":
        _write_row(service, sheet_id, title, 1, PRICE_HEADER)
        existing = [PRICE_HEADER]
    from products.catalog import product_code_key

    wanted_name = " ".join(str(item["product"] or "").split()).casefold()
    code_matches = []
    row_number = None
    for offset, row in enumerate(existing[1:], start=2):
        if len(row) < 2 or _text(row[0]) != item["date"]:
            continue
        sheet_code = _text(row[1])
        if sheet_code != item["code"] and product_code_key(sheet_code) != product_code_key(item["code"]):
            continue
        sheet_name = " ".join(_text(row[2] if len(row) > 2 else "").split()).casefold()
        if sheet_code == item["code"] or (wanted_name and sheet_name == wanted_name):
            row_number = offset
            break
        code_matches.append(offset)
    if row_number is None and len(code_matches) == 1:
        row_number = code_matches[0]
    values = _price_values(item)
    if row_number:
        _write_row(service, sheet_id, title, row_number, values)
    else:
        _write_rows(service, sheet_id, title, len(existing) + 1, [values])


def _paint_price_tabs(service, sheet_id):
    ids = _sheet_ids(service, sheet_id)
    colors = {"Price · Scooty": "#2f6fed", "Price · Cells": "#059669"}
    requests = []
    for title, color in colors.items():
        sid = ids.get(title)
        if sid is None:
            continue
        requests.append(
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": sid,
                        "tabColor": _rgb(color),
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "tabColor,gridProperties.frozenRowCount",
                }
            }
        )
        requests.append(_fill(sid, 0, 1, 0, 6, color, bold=True, size=11, align="CENTER", color="#ffffff"))
    if requests:
        service.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}).execute()
