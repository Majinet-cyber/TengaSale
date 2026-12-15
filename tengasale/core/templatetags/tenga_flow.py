"""Template tags for the shared Tenga Flow components."""

from django import template

from core.weave import weave_strip

register = template.Library()


@register.simple_tag
def weave(seed, done, total, label="", columns=None, live=True):
    return weave_strip(seed, done, total, label=label, columns=columns, live=live)


@register.filter
def mask_id(value, show=3):
    """Show only the last characters of a sensitive identifier."""
    text = str(value or "")
    show = int(show)
    if len(text) <= show:
        return text
    return "•" * min(len(text) - show, 5) + text[-show:]


@register.filter
def device_state(profile):
    from applications.lifecycle import device_control

    return device_control(profile)


@register.inclusion_tag("flow/_status.html")
def status_chip(application):
    from applications.lifecycle import status_for

    return {"status": status_for(application)}


APPLICATION_STEPS = ("Customer details", "Phone deal", "KYC & documents", "Location", "Income & work", "Review & submit", "Signature")


@register.simple_tag
def application_steps(current, app=None):
    """The seven application steps with their state, and how many cloth tiles are woven.

    With `app`, an earlier step counts as done only when its answers are really there.
    """
    current = int(current)
    done = set(range(1, current))
    if getattr(app, "pk", None):
        from applications import flow_helpers as flow

        checks = {1: flow.customer_details_complete, 2: flow.application_has_complete_deal,
                  3: flow.kyc_images_complete, 4: flow.location_step_complete, 5: flow.work_step_complete}
        finished = {number for number, check in checks.items() if check(app)}
        if len(finished) == len(checks):
            finished.add(6)
        done &= finished
    return {
        "woven": len(done) * 2,
        "steps": [{"label": label, "state": "current" if i == current else "done" if i in done else "todo"}
                  for i, label in enumerate(APPLICATION_STEPS, 1)],
    }


@register.simple_tag
def review_steps(review, step, total_steps=6):
    """Underwriter review steps, ticked only where answers were saved."""
    from sales.evidence import review_progress

    return review_progress(review or None, int(step), int(total_steps or 6))
