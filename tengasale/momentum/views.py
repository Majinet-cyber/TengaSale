from django import forms
from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.shortcuts import redirect, render

from accounts.decorators import hq_required, merchant_required
from core.models import AuditLog
from core.view_safety import safe_page

from .models import MomentumEvent, MomentumRules
from .services import summary


@merchant_required
@safe_page("Momentum")
def momentum(request):
    return render(request, "momentum/home.html", {
        "m": summary(request.user), "seed": f"merchant-{request.user.pk}", "page_heading": "Momentum",
    })


class RulesForm(forms.ModelForm):
    class Meta:
        model = MomentumRules
        fields = ["is_enabled", "activation_points", "clean_application_points", "completed_contract_points",
                  "weekly_goal", "monthly_goal"]
        labels = {
            "is_enabled": "Show Momentum to merchants",
            "activation_points": "Points for a verified activation",
            "clean_application_points": "Extra points when nothing was sent back",
            "completed_contract_points": "Points when a customer finishes paying",
            "weekly_goal": "Weekly goal (activations)",
            "monthly_goal": "Monthly goal (activations)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != "is_enabled":
                field.widget.attrs.update({"class": "tf-input", "min": 1 if "goal" in name else 0, "inputmode": "numeric"})
        for i, level in enumerate(self.instance.levels):
            if i:
                self.fields[f"level_{i}"] = forms.IntegerField(
                    label=f"{level['name']} starts at", min_value=1, initial=level["points"],
                    widget=forms.NumberInput(attrs={"class": "tf-input", "inputmode": "numeric"}))

    def clean(self):
        data = super().clean()
        levels = [dict(row) for row in self.instance.levels]
        for i in range(1, len(levels)):
            levels[i]["points"] = data.get(f"level_{i}") or 0
        if any(a["points"] >= b["points"] for a, b in zip(levels, levels[1:])):
            raise forms.ValidationError("Each level needs more points than the one before it.")
        for name in ("weekly_goal", "monthly_goal"):
            if data.get(name) == 0:
                self.add_error(name, "A goal must be at least 1.")
        self.instance.levels = levels
        return data


def _snapshot(rules):
    names = ("is_enabled", "activation_points", "clean_application_points", "completed_contract_points",
             "weekly_goal", "monthly_goal", "levels")
    return {name: getattr(rules, name) for name in names}


@hq_required(sensitive=True)
@safe_page("Momentum rules")
def hq_momentum_rules(request):
    rules = MomentumRules.current()
    before = _snapshot(rules)
    form = RulesForm(request.POST or None, instance=rules)
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        saved.updated_by = request.user
        saved.save()
        AuditLog.objects.create(user=request.user, action="momentum_rules_change", object_type="MomentumRules",
                                object_id="1", old_value=before, new_value=_snapshot(saved))
        messages.success(request, "Momentum rules saved. New points apply to new awards; points already earned stay.")
        return redirect("hq_momentum_rules")
    live = Q(voided_at__isnull=True)
    top = (MomentumEvent.objects.filter(live).values("user__username", "user__first_name", "user__last_name")
           .annotate(points=Sum("points"), activations=Count("pk", filter=Q(kind=MomentumEvent.KIND_ACTIVATION)))
           .order_by("-points", "user__username")[:10])
    return render(request, "momentum/hq_rules.html", {
        "form": form, "rules": rules, "top": top, "page_heading": "Momentum",
        "totals": MomentumEvent.objects.aggregate(
            points=Sum("points", filter=live), activations=Count("pk", filter=live & Q(kind=MomentumEvent.KIND_ACTIVATION)),
            people=Count("user", filter=live, distinct=True), voided=Count("pk", filter=Q(voided_at__isnull=False))),
    })
