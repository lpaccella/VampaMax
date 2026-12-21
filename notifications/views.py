from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.paginator import EmptyPage, Paginator
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .config import private_origin
from .forms import DeliveryResolutionForm, HistoryFilterForm, NotificationPreferencesForm
from .models import DeliveryAttempt, DeliveryResult, DeliveryStatus, NotificationEvent, NotificationPreferences
from .recovery import ResolutionConflict, resolve_uncertain


def _transport_status(active):
    # Compose gives only the worker its delivery settings. Never load a token
    # or infer the worker's readiness from the web process.
    if not settings.TELEGRAM_REAL_ENABLED or not settings.TELEGRAM_SENDER:
        return "Disabled in this process"
    if not active:
        return "Blocked by inactive preferences"
    try:
        private_origin()
    except ImproperlyConfigured:
        return "Blocked by private link configuration"
    if not settings.TELEGRAM_TOKEN_FILE:
        return "Sender credentials not configured"
    return "Enabled in this process · credentials and delivery unverified"


def _require_owner(user, *, lock=False):
    users = get_user_model().objects.only("pk", "is_active")
    if lock:
        users = users.select_for_update()
    try:
        owner = users.get()
    except (users.model.DoesNotExist, users.model.MultipleObjectsReturned):
        raise PermissionDenied from None
    if owner.pk != user.pk or not owner.is_active:
        raise PermissionDenied


def _preferences(user, *, lock=False):
    # The single owner also serializes first saves before a preferences row exists.
    _require_owner(user, lock=lock)
    preferences = NotificationPreferences.objects.filter(scope="installation")
    if lock:
        preferences = preferences.select_for_update()
    return preferences.first() or NotificationPreferences()


@sensitive_post_parameters()
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_variables()
def notification_settings(request):
    errors = []
    if request.method == "POST":
        with transaction.atomic():
            submitted = NotificationPreferencesForm(request.POST, instance=_preferences(request.user, lock=True))
            if submitted.is_valid():
                submitted.save()
                return redirect("notifications:settings")
            errors = [message for messages in submitted.errors.values() for message in messages]

    # ModelForm validation mutates its instance. Display only persisted values
    # after rejection, including the activation and transport indicators.
    preferences = _preferences(request.user)
    complete = preferences.is_complete
    active = preferences.enabled and complete
    return render(request, "notifications/settings.html", {
        "form": NotificationPreferencesForm(instance=preferences),
        "errors": errors,
        "recipient": preferences.masked_recipient,
        "complete": complete,
        "active": active,
        "transport_status": _transport_status(active),
    }, status=400 if errors else 200)


def _history_page(filters):
    # Load only the internal identifiers needed by the private links. Never
    # resolve a historical recipient through the current chat configuration.
    attempts = DeliveryAttempt.objects.select_related("resolution__reviewer").only(
        "event_id", "number", "started_at", "possible_send_at", "finished_at", "next_retry_at",
        "result", "error_code", "message_id", "resolution__reviewed_at", "resolution__reason",
        "resolution__verification", "resolution__reviewer__username",
    )
    events = NotificationEvent.objects.select_related("item").only(
        "kind", "status", "created_at", "local_date", "exhaustion_id",
        "item__company_id", "item__resource_id", "item__assessment_id",
    ).prefetch_related(Prefetch("attempts", queryset=attempts, to_attr="history"))
    paginator = Paginator(filters.filter_events(events).order_by("-created_at", "-pk"), 25)
    page = paginator.page(filters.cleaned_data["page"])
    for event in page:
        latest = event.history[-1] if event.history else None
        if (event.status == DeliveryStatus.UNCERTAIN and latest
                and latest.result == DeliveryResult.UNCERTAIN and not hasattr(latest, "resolution")):
            event.review_form = DeliveryResolutionForm(
                initial={"attempt_id": latest.pk}, auto_id=f"review-{event.pk}-%s",
            )
    return page


def _history(request, filters, *, error=None, status=200):
    try:
        page = _history_page(filters) if filters.is_valid() else None
    except EmptyPage:
        page = None
    # Never echo an untrusted filter value into a control or navigation link.
    context = {
        "filters": filters if page is not None else HistoryFilterForm(),
        "filter_error": page is None, "page": page, "error": error,
    }
    if page:
        context.update(
            query=filters.query(),
            previous_query=filters.query(page.previous_page_number()) if page.has_previous() else None,
            next_query=filters.query(page.next_page_number()) if page.has_next() else None,
        )
    return render(request, "notifications/history.html", context, status=status)


@never_cache
@login_required
@require_safe
def notification_history(request):
    _require_owner(request.user)
    return _history(request, HistoryFilterForm(request.GET))


@sensitive_post_parameters()
@never_cache
@login_required
@require_POST
@sensitive_variables()
def resolve_delivery(request, event_id):
    _require_owner(request.user)
    if not 0 < event_id < 2**63:
        raise Http404
    filters = HistoryFilterForm(request.GET)
    form = DeliveryResolutionForm(request.POST)
    if not filters.is_valid() or not form.is_valid():
        return _history(
            request, filters, status=400,
            error="Reload the event and provide a reason and verification of up to 1,500 characters each.",
        )
    try:
        resolve_uncertain(reviewer=request.user, event_id=event_id, **form.cleaned_data)
    except NotificationEvent.DoesNotExist:
        raise Http404 from None
    except ResolutionConflict:
        return _history(request, filters, status=409, error="This review has changed. Check the latest history.")
    except ValidationError:
        return _history(request, filters, status=400, error="Remove secrets, links and message contents from both fields.")
    return redirect(f"{reverse('notifications:history')}{filters.query()}#event-{event_id}")
