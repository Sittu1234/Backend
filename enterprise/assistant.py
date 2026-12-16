"""Staff assistant. Answers from this user's ERP data. Uses Gemini or OpenAI when a key is set."""

import json
import re
import urllib.error
import urllib.request
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from attendance.models import Attendance
from core.scoping import invoice_queryset
from invoices.models import ProformaInvoice
from products.models import Product

from .models import Lead, ServiceTicket, StockBalance
from .services import draft_email, draft_whatsapp, followup_suggestion, score_lead


def _lead_qs(user):
    qs = Lead.objects.all()
    if user.is_admin or user.is_manager or user.is_md:
        return qs
    if user.is_sales or user.is_counselling:
        return qs.filter(assigned_to=user) | qs.filter(created_by=user)
    if user.is_digital_marketing:
        return qs
    return qs.none()


def _money(value):
    return f"₹{Decimal(value or 0):,.0f}"


def _snapshot(user):
    today = timezone.localdate()
    leads = _lead_qs(user).exclude(status__in=["won", "lost"])
    due = leads.filter(next_follow_up__date__lte=today).order_by("next_follow_up")[:8]
    top = sorted(leads, key=lambda row: row.priority_score or 0, reverse=True)[:6]
    facts = {
        "user": user.name,
        "role": user.role,
        "open_leads": leads.count(),
        "negotiation": leads.filter(status="negotiation").count(),
        "followups_due": [
            {
                "number": row.lead_number,
                "company": row.company_name,
                "contact": row.contact_person,
                "status": row.status,
                "when": row.next_follow_up.strftime("%d %b %H:%M") if row.next_follow_up else "",
            }
            for row in due
        ],
        "top_leads": [
            {
                "number": row.lead_number,
                "company": row.company_name,
                "score": row.priority_score,
                "status": row.status,
                "interest": row.product_interest,
            }
            for row in top
        ],
    }
    if user.is_admin or user.is_md or user.is_manager or user.is_accountant or user.is_sales:
        invoices = invoice_queryset(ProformaInvoice.objects.exclude(status="cancelled"), user)
        invoiced = invoices.filter(status="invoiced")
        outstanding = Decimal("0")
        for row in invoiced.only("grand_total", "advance_received")[:400]:
            outstanding += row.balance_due
        facts["invoices"] = invoices.count()
        facts["outstanding"] = str(outstanding)
    if user.is_admin or user.is_md or user.is_manager or user.is_accountant:
        low = []
        totals = StockBalance.objects.values("product_id").annotate(qty=Sum("qty"))
        qty_by_product = {row["product_id"]: row["qty"] or 0 for row in totals}
        for product in Product.objects.filter(is_active=True, min_stock__gt=0)[:80]:
            qty = qty_by_product.get(product.id, 0)
            if qty <= product.min_stock:
                low.append({"code": product.product_code, "name": product.product_name, "qty": str(qty), "min": str(product.min_stock)})
        facts["low_stock"] = low[:8]
    if user.is_admin or user.is_md or user.is_manager or user.is_hr:
        facts["present_today"] = Attendance.objects.filter(date=today, status="present").count()
    if user.is_admin or user.is_md or user.is_manager or user.is_sales or user.is_technician:
        facts["open_tickets"] = ServiceTicket.objects.exclude(status="closed").count()
    return facts


def _hindi(text):
    return bool(re.search(r"[\u0900-\u097F]", text)) or bool(
        re.search(r"\b(aaj|kitna|kitne|kaun|baki|baaki|hai|dikhao|batao|follow)\b", text, re.I)
    )


def _lines(items, hindi):
    if not items:
        return "Koi record nahi." if hindi else "No records."
    return "\n".join(f"• {item}" for item in items)


def _local_reply(user, message, facts):
    q = (message or "").strip()
    low = q.lower()
    hi = _hindi(q)
    lead_no = re.search(r"\bLD-\d{4}-\d+\b", q, re.I)
    if lead_no:
        lead = _lead_qs(user).filter(lead_number__iexact=lead_no.group(0)).first()
        if not lead:
            return "Yeh lead aapke account par nahi mili." if hi else "That lead is not on your account."
        score = score_lead(lead)
        if hi:
            return (
                f"{lead.lead_number} · {lead.company_name} · score {score} · {lead.status}\n"
                f"{followup_suggestion(lead)}\n\nWhatsApp:\n{draft_whatsapp(lead)}"
            )
        return (
            f"{lead.lead_number} · {lead.company_name} · score {score} · {lead.status}\n"
            f"{followup_suggestion(lead)}\n\nEmail:\n{draft_email(lead)}"
        )

    if any(word in low for word in ("follow", "call", "overdue", "aaj", "today", "due")):
        rows = [
            f"{row['number']} · {row['company']} · {row['contact']} · {row['when'] or 'no date'}"
            for row in facts["followups_due"]
        ]
        title = "Aaj ya overdue follow-up:" if hi else "Due or overdue follow-ups:"
        return f"{title}\n{_lines(rows, hi)}"

    if any(word in low for word in ("lead", "pipeline", "score", "hot", "enquiry", "inquiry")):
        rows = [
            f"{row['number']} · {row['company']} · score {row['score']} · {row['status']}"
            + (f" · {row['interest']}" if row["interest"] else "")
            for row in facts["top_leads"]
        ]
        title = (
            f"Open leads: {facts['open_leads']}. Negotiation: {facts['negotiation']}. Top list:"
            if not hi
            else f"Open leads {facts['open_leads']} hain. Negotiation mein {facts['negotiation']}. Top list:"
        )
        return f"{title}\n{_lines(rows, hi)}"

    if any(word in low for word in ("payment", "outstanding", "due", "baki", "baaki", "invoice", "collection", "paise")):
        if "outstanding" not in facts:
            return "Payment ka total aapke role par nahi khulta." if hi else "Payment totals are not available for your role."
        if hi:
            return f"Aapke scope mein invoices {facts['invoices']} hain. Invoiced outstanding {_money(facts['outstanding'])} hai."
        return f"Invoices in your scope: {facts['invoices']}. Invoiced outstanding: {_money(facts['outstanding'])}."

    if any(word in low for word in ("stock", "inventory", "godown", "maal", "kam")):
        if "low_stock" not in facts:
            return "Stock sirf accounts aur admin ko dikhta hai." if hi else "Stock is visible to accounts and admin."
        rows = [f"{row['code']} · {row['name']} · qty {row['qty']} / min {row['min']}" for row in facts["low_stock"]]
        title = "Minimum se kam ya barabar stock:" if hi else "At or below minimum stock:"
        return f"{title}\n{_lines(rows, hi)}"

    if any(word in low for word in ("ticket", "service", "complaint", "warranty")):
        if "open_tickets" not in facts:
            return "Service tickets aapke role par nahi khulte." if hi else "Service tickets are not on your role."
        if hi:
            return f"Khule service tickets: {facts['open_tickets']}. Naya ticket dealer portal se ya Service screen se aata hai."
        return f"Open service tickets: {facts['open_tickets']}. New tickets come from the dealer portal or the Service screen."

    if any(word in low for word in ("attendance", "punch", "hazri", "hajri", "present")):
        if "present_today" not in facts:
            return "Aaj ki company attendance HR aur MD screen par hai. Apna punch Attendance page se hota hai." if hi else "Company attendance is on the HR and MD screens. Your own punch is on the Attendance page."
        if hi:
            return f"Aaj present mark hue log: {facts['present_today']}."
        return f"People marked present today: {facts['present_today']}."

    if any(word in low for word in ("quotation", "quote", "gst", " pi", "pi ", "portal")):
        if hi:
            return (
                "Quotation Sales → Quotations se banti hai. Dealer aur product chunein. "
                "Same state par CGST+SGST, doosre state par IGST. PDF Orders mein dealer ko dikhti hai. "
                "Dealer portal par woh sirf apna order, catalog, ticket aur warranty dekhta hai."
            )
        return (
            "Create a quotation under Sales → Quotations. Pick the dealer and products. "
            "Same state uses CGST+SGST, another state uses IGST. The dealer sees that PDF in the portal, "
            "along with their own catalog, tickets and warranty claims."
        )

    bits = [f"Open leads {facts['open_leads']}, negotiation {facts['negotiation']}, follow-ups due {len(facts['followups_due'])}."]
    if "outstanding" in facts:
        bits.append(f"Outstanding {_money(facts['outstanding'])}.")
    if "low_stock" in facts:
        bits.append(f"Low-stock items {len(facts['low_stock'])}.")
    if "open_tickets" in facts:
        bits.append(f"Open tickets {facts['open_tickets']}.")
    if "present_today" in facts:
        bits.append(f"Present today {facts['present_today']}.")
    hint = (
        "Poocch sakte ho: aaj ke follow-up, top leads, payment baaki, kam stock, tickets."
        if hi
        else "You can ask: today's follow-ups, top leads, outstanding, low stock, tickets."
    )
    return " ".join(bits) + " " + hint


def _llm_reply(message, history, facts):
    system = (
        "You are the SPARS ERP assistant for Kalpana Traders. "
        "Answer in the same language as the user, Hindi or English. "
        "Use only the JSON facts. If a number is absent, say you do not have it. "
        "Do not invent customers, amounts, or stock. Keep the reply under 120 words. "
        "Never reveal bank accounts, passwords, or tokens."
    )
    payload_user = json.dumps({"facts": facts, "history": history[-6:], "question": message}, default=str)
    openai_key = getattr(settings, "OPENAI_API_KEY", "") or ""
    gemini_key = getattr(settings, "GEMINI_API_KEY", "") or ""
    if openai_key:
        body = json.dumps(
            {
                "model": "gpt-4o-mini",
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": payload_user},
                ],
            }
        ).encode()
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=25) as res:
            data = json.loads(res.read().decode())
        return data["choices"][0]["message"]["content"].strip(), "openai"
    if gemini_key:
        body = json.dumps(
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": payload_user}]}],
            }
        ).encode()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as res:
            data = json.loads(res.read().decode())
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return text.strip(), "gemini"
    return "", ""


def answer(user, message, history=None):
    message = (message or "").strip()[:1000]
    if not message:
        raise ValueError("Message is required.")
    facts = _snapshot(user)
    history = [
        {"role": item.get("role"), "content": str(item.get("content") or "")[:500]}
        for item in (history or [])
        if item.get("role") in ("user", "assistant")
    ][-6:]
    try:
        reply, mode = _llm_reply(message, history, facts)
        if reply:
            return {"reply": reply, "mode": mode}
    except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, ValueError):
        pass
    return {"reply": _local_reply(user, message, facts), "mode": "company"}
