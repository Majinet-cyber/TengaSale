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
def application_steps(current):
    """The seven application steps with their state, and how many cloth tiles are woven."""
    current = int(current)
    return {
        "woven": (current - 1) * 2,
        "steps": [{"label": label, "state": "done" if i < current else "current" if i == current else "todo"}
                  for i, label in enumerate(APPLICATION_STEPS, 1)],
    }
