from datetime import datetime, time
from zoneinfo import ZoneInfo


CAT_ZONE = ZoneInfo("Africa/Blantyre")
WEEKDAY_OPEN = time(9, 0)
WEEKDAY_CLOSE = time(18, 0)
SATURDAY_CLOSE = time(17, 0)


def current_cat_time():
    return datetime.now(CAT_ZONE)


def is_business_hours(now=None):
    now = now or current_cat_time()
    if now.tzinfo is None:
        now = now.replace(tzinfo=CAT_ZONE)
    now = now.astimezone(CAT_ZONE)

    if now.weekday() == 6:
        return False
    if now.weekday() == 5:
        return WEEKDAY_OPEN <= now.time() < SATURDAY_CLOSE
    return WEEKDAY_OPEN <= now.time() < WEEKDAY_CLOSE


def business_hours_context(now=None):
    now = now or current_cat_time()
    return {
        "is_business_hours": is_business_hours(now),
        "business_hours_now": now.astimezone(CAT_ZONE),
        "business_hours_label": "Monday-Friday: 9am-6pm CAT; Saturday: 9am-5pm CAT; Sunday: closed",
    }


def next_opening(now=None):
    """Next time reviews resume, in Africa/Blantyre."""
    from datetime import timedelta

    now = (now or current_cat_time()).astimezone(CAT_ZONE)
    day = now
    for _ in range(8):
        opens = day.replace(hour=WEEKDAY_OPEN.hour, minute=0, second=0, microsecond=0)
        if day.weekday() != 6 and opens > now:
            return opens
        day = (day + timedelta(days=1)).replace(hour=0, minute=0)
    return None


def after_hours_notice(now=None, *, reviewer=False):
    """Short merchant notice, only when it is actually after hours."""
    now = now or current_cat_time()
    if is_business_hours(now):
        return ""
    nxt = next_opening(now)
    if not nxt:
        return ""
    local_now = now.astimezone(CAT_ZONE)
    when = "today" if nxt.date() == local_now.date() else ("tomorrow" if (nxt.date() - local_now.date()).days == 1 else nxt.strftime("%A"))
    resume = f"Reviews resume {when} at {nxt.strftime('%H:%M')}."
    return resume if reviewer else f"{resume} You can still start and submit applications."
