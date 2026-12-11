from django.utils import timezone

from .models import Notification

KIND_ALIASES = {
    "followup": Notification.Kind.FOLLOW_UP,
    "follow-up": Notification.Kind.FOLLOW_UP,
    "follow_up": Notification.Kind.FOLLOW_UP,
}


def _normalize_kind(kind):
    raw = str(kind or "").strip()
    if raw in KIND_ALIASES:
        return KIND_ALIASES[raw]
    valid = {choice[0] for choice in Notification.Kind.choices}
    if raw in valid:
        return raw
    return Notification.Kind.SYSTEM


def notify(user, kind, title, body="", link=""):
    """Create an in-app notification. Same user + kind + link (or title) is unique per local day."""
    if not user:
        return None
    kind = _normalize_kind(kind)
    title = str(title or "")[:200]
    body = str(body or "")
    link = str(link or "")[:255]
    today = timezone.localdate()
    qs = Notification.objects.filter(user=user, kind=kind, created_at__date=today)
    if link:
        qs = qs.filter(link=link)
    else:
        qs = qs.filter(title=title)
    existing = qs.order_by("id").first()
    if existing:
        return existing
    return Notification.objects.create(user=user, kind=kind, title=title, body=body, link=link)
