"""Staff-only Super Admin panel: dashboard, users, strategies, accounts, inbox and content."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from trading.content import (
    ContentError,
    delete_content,
    load_collection,
    read_content,
    slug_exists,
    write_content,
)
from trading.models import (
    BotConfig,
    ContactInquiry,
    Strategy,
    Trade,
    TradingAccount,
)
from trading.strategy_catalog import strategy_for_type

from .access import is_superadmin, staff_required
from .collections import CONTENT_COLLECTIONS, get_collection
from .forms import (
    AccountCreateForm,
    AccountEditForm,
    AdminUserCreateForm,
    AdminUserEditForm,
    ContentForm,
    StrategyForm,
)

User = get_user_model()

PER_PAGE = 25


def _paginate(request, queryset, per_page=PER_PAGE):
    return Paginator(queryset, per_page).get_page(request.GET.get("page"))


def _search(query, *fields):
    if not query:
        return Q()
    condition = Q()
    for field in fields:
        condition |= Q(**{f"{field}__icontains": query})
    return condition


@never_cache
def login_view(request):
    """Sign in to the Super Admin panel. Staff/superuser access only."""
    next_url = request.GET.get("next") or request.POST.get("next") or reverse("superadmin:dashboard")
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = reverse("superadmin:dashboard")

    if request.user.is_authenticated:
        if is_superadmin(request.user):
            return redirect(next_url)
        logout(request)

    error = None
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active and is_superadmin(user):
            login(request, user)
            return redirect(next_url)
        if user is not None and user.is_active:
            error = "This account does not have Super Admin access."
        else:
            error = "Invalid credentials."
    return render(
        request,
        "superadmin/login.html",
        {"error": error, "next": next_url},
    )


@require_POST
def logout_view(request):
    logout(request)
    return redirect("superadmin:login")


@staff_required
def dashboard_view(request):
    account_qs = TradingAccount.objects.all()
    bot_qs = BotConfig.objects.all()
    trade_qs = Trade.objects.all()

    stats = {
        "users_total": User.objects.count(),
        "users_staff": User.objects.filter(
            Q(is_staff=True) | Q(is_superuser=True)
        ).distinct().count(),
        "users_active": User.objects.filter(is_active=True).count(),
        "strategies_total": Strategy.objects.count(),
        "strategies_active": Strategy.objects.filter(is_active=True).count(),
        "accounts_total": account_qs.count(),
        "accounts_active": account_qs.filter(is_active=True).count(),
        "bots_total": bot_qs.count(),
        "bots_active": bot_qs.filter(is_active=True).count(),
        "trades_open": trade_qs.filter(status="OPEN").count(),
        "trades_closed": trade_qs.filter(status="CLOSED").count(),
        "pnl_total": trade_qs.filter(status="CLOSED").aggregate(total=Sum("pnl"))["total"]
        or Decimal("0"),
        "inquiries_total": ContactInquiry.objects.count(),
        "inquiries_open": ContactInquiry.objects.filter(is_handled=False).count(),
        "inquiries_open_contact": ContactInquiry.objects.filter(
            is_handled=False, kind="contact"
        ).count(),
        "inquiries_open_automation": ContactInquiry.objects.filter(
            is_handled=False, kind="automation"
        ).count(),
    }

    recent_users = User.objects.order_by("-date_joined")[:5]
    recent_strategies = Strategy.objects.order_by("-updated_at")[:5]
    recent_accounts = (
        account_qs.select_related("user")
        .annotate(bots_count=Count("bots"))
        .order_by("-updated_at")[:5]
    )
    recent_inquiries = ContactInquiry.objects.order_by("-created_at")[:5]

    return render(
        request,
        "superadmin/dashboard.html",
        {
            "active": "dashboard",
            "stats": stats,
            "recent_users": recent_users,
            "recent_strategies": recent_strategies,
            "recent_accounts": recent_accounts,
            "recent_inquiries": recent_inquiries,
        },
    )


# --------------------------------------------------------------------------- #
# Users
# --------------------------------------------------------------------------- #
@staff_required
def user_list(request):
    query = (request.GET.get("q") or "").strip()
    users = (
        User.objects.all()
        .annotate(accounts_count=Count("trading_accounts", distinct=True))
        .filter(_search(query, "username", "email", "first_name", "last_name"))
        .order_by("-date_joined")
    )
    return render(
        request,
        "superadmin/users/list.html",
        {"active": "users", "page_obj": _paginate(request, users), "q": query},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def user_create(request):
    form = AdminUserCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        messages.success(request, f"User “{user.username}” created.")
        return redirect("superadmin:users")
    return render(
        request,
        "superadmin/users/form.html",
        {"active": "users", "form": form, "mode": "create", "object": None},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def user_edit(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    form = AdminUserEditForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        if user.pk == request.user.pk and not (
            form.cleaned_data.get("is_staff") or form.cleaned_data.get("is_superuser")
        ):
            form.add_error(None, "You cannot remove your own staff/superuser access.")
        else:
            form.save()
            messages.success(request, f"User “{user.username}” updated.")
            return redirect("superadmin:users")
    return render(
        request,
        "superadmin/users/form.html",
        {"active": "users", "form": form, "mode": "edit", "object": user},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def user_delete(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    if request.method == "POST":
        if user.pk == request.user.pk:
            messages.error(request, "You cannot delete your own account.")
            return redirect("superadmin:users")
        if user.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
            messages.error(request, "Cannot delete the last superuser.")
            return redirect("superadmin:users")
        username = user.username
        user.delete()
        messages.success(request, f"User “{username}” deleted.")
        return redirect("superadmin:users")
    return render(
        request,
        "superadmin/confirm_delete.html",
        {
            "active": "users",
            "title": "Delete user",
            "object_label": user.username,
            "warning": "Their trading accounts will be kept but unlinked.",
            "cancel_url": reverse("superadmin:users"),
        },
    )


# --------------------------------------------------------------------------- #
# Strategies
# --------------------------------------------------------------------------- #
@staff_required
def strategy_list(request):
    query = (request.GET.get("q") or "").strip()
    strategies = (
        Strategy.objects.all()
        .annotate(accounts_count=Count("account_strategies", distinct=True))
        .filter(_search(query, "slug", "name", "short_name", "tagline"))
        .order_by("id")
    )
    return render(
        request,
        "superadmin/strategies/list.html",
        {"active": "strategies", "page_obj": _paginate(request, strategies), "q": query},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def strategy_create(request):
    form = StrategyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        strategy = form.save()
        messages.success(request, f"Strategy “{strategy.name}” created.")
        return redirect("superadmin:strategies")
    return render(
        request,
        "superadmin/strategies/form.html",
        {"active": "strategies", "form": form, "mode": "create", "object": None},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def strategy_edit(request, strategy_id):
    strategy = get_object_or_404(Strategy, pk=strategy_id)
    form = StrategyForm(request.POST or None, instance=strategy)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Strategy “{strategy.name}” updated.")
        return redirect("superadmin:strategies")
    return render(
        request,
        "superadmin/strategies/form.html",
        {"active": "strategies", "form": form, "mode": "edit", "object": strategy},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def strategy_delete(request, strategy_id):
    strategy = get_object_or_404(Strategy, pk=strategy_id)
    if request.method == "POST":
        name = strategy.name
        strategy.delete()
        messages.success(request, f"Strategy “{name}” deleted.")
        return redirect("superadmin:strategies")
    return render(
        request,
        "superadmin/confirm_delete.html",
        {
            "active": "strategies",
            "title": "Delete strategy",
            "object_label": strategy.name,
            "warning": "Account strategy links and copied account trades will be removed.",
            "cancel_url": reverse("superadmin:strategies"),
        },
    )


# --------------------------------------------------------------------------- #
# Trading accounts
# --------------------------------------------------------------------------- #
@staff_required
def account_list(request):
    query = (request.GET.get("q") or "").strip()
    accounts = (
        TradingAccount.objects.all()
        .select_related("user")
        .annotate(bots_count=Count("bots", distinct=True))
        .filter(_search(query, "name", "slug", "user__username", "user__email"))
        .order_by("id")
    )
    return render(
        request,
        "superadmin/accounts/list.html",
        {"active": "accounts", "page_obj": _paginate(request, accounts), "q": query},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def account_create(request):
    form = AccountCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        account = form.save()
        messages.success(request, f"Account “{account.name}” created.")
        return redirect("superadmin:accounts")
    return render(
        request,
        "superadmin/accounts/form.html",
        {"active": "accounts", "form": form, "mode": "create", "object": None},
    )


@staff_required
@require_http_methods(["GET", "POST"])
def account_edit(request, account_id):
    account = get_object_or_404(TradingAccount, pk=account_id)
    form = AccountEditForm(request.POST or None, instance=account)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Account “{account.name}” updated.")
        return redirect("superadmin:accounts")
    return render(
        request,
        "superadmin/accounts/form.html",
        {
            "active": "accounts",
            "form": form,
            "mode": "edit",
            "object": account,
            "bots_count": account.bots.count(),
        },
    )


@staff_required
@require_http_methods(["GET", "POST"])
def account_delete(request, account_id):
    account = get_object_or_404(TradingAccount, pk=account_id)
    if request.method == "POST":
        name = account.name
        account.delete()
        messages.success(request, f"Account “{name}” deleted.")
        return redirect("superadmin:accounts")
    return render(
        request,
        "superadmin/confirm_delete.html",
        {
            "active": "accounts",
            "title": "Delete trading account",
            "object_label": account.name,
            "warning": (
                f"This cascades to {account.bots.count()} bot(s), their trades, "
                "watchlist items and portfolio snapshots."
            ),
            "cancel_url": reverse("superadmin:accounts"),
        },
    )


# --------------------------------------------------------------------------- #
# Inbox / contact & automation inquiries
# --------------------------------------------------------------------------- #
@staff_required
def inquiry_list(request):
    kind = (request.GET.get("kind") or "").strip().lower()
    status = (request.GET.get("status") or "").strip().lower()
    query = (request.GET.get("q") or "").strip()

    inquiries = ContactInquiry.objects.all()
    if kind in dict(ContactInquiry.KIND_CHOICES):
        inquiries = inquiries.filter(kind=kind)
    if status == "open":
        inquiries = inquiries.filter(is_handled=False)
    elif status == "handled":
        inquiries = inquiries.filter(is_handled=True)
    inquiries = inquiries.filter(
        _search(query, "name", "email", "company", "role", "message", "source")
    ).order_by("-created_at")

    counts = {
        "all": ContactInquiry.objects.count(),
        "contact": ContactInquiry.objects.filter(kind="contact").count(),
        "automation": ContactInquiry.objects.filter(kind="automation").count(),
        "open": ContactInquiry.objects.filter(is_handled=False).count(),
    }
    return render(
        request,
        "superadmin/inquiries/list.html",
        {
            "active": "inquiries",
            "page_obj": _paginate(request, inquiries),
            "q": query,
            "kind": kind,
            "status": status,
            "counts": counts,
            "kind_choices": ContactInquiry.KIND_CHOICES,
        },
    )


@staff_required
def inquiry_detail(request, inquiry_id):
    inquiry = get_object_or_404(ContactInquiry, pk=inquiry_id)
    return render(
        request,
        "superadmin/inquiries/detail.html",
        {"active": "inquiries", "inquiry": inquiry},
    )


@staff_required
@require_POST
def inquiry_toggle(request, inquiry_id):
    inquiry = get_object_or_404(ContactInquiry, pk=inquiry_id)
    inquiry.is_handled = not inquiry.is_handled
    inquiry.save(update_fields=["is_handled"])
    messages.success(
        request,
        "Inquiry marked as handled." if inquiry.is_handled else "Inquiry reopened.",
    )
    return redirect("superadmin:inquiry_detail", inquiry_id=inquiry.id)


@staff_required
@require_http_methods(["GET", "POST"])
def inquiry_delete(request, inquiry_id):
    inquiry = get_object_or_404(ContactInquiry, pk=inquiry_id)
    if request.method == "POST":
        label = f"{inquiry.name} <{inquiry.email}>"
        inquiry.delete()
        messages.success(request, f"Inquiry from {label} deleted.")
        return redirect("superadmin:inquiries")
    return render(
        request,
        "superadmin/confirm_delete.html",
        {
            "active": "inquiries",
            "title": "Delete inquiry",
            "object_label": f"{inquiry.name} <{inquiry.email}>",
            "warning": "This permanently removes the form submission from the inbox.",
            "cancel_url": reverse("superadmin:inquiry_detail", args=[inquiry.id]),
        },
    )


# --------------------------------------------------------------------------- #
# Content (articles / learn / alternatives / legal)
# --------------------------------------------------------------------------- #
def _content_config(collection: str):
    key, config = get_collection(collection)
    if config is None:
        raise Http404("Unknown content collection")
    return key, config


@staff_required
def content_list(request, collection):
    key, config = _content_config(collection)
    query = (request.GET.get("q") or "").strip().lower()
    items = load_collection(key)
    if query:
        items = [
            item
            for item in items
            if query in (item.get("title") or "").lower()
            or query in (item.get("slug") or "").lower()
            or query in (item.get("description") or "").lower()
        ]
    return render(
        request,
        "superadmin/content/list.html",
        {
            "active": "content",
            "collection_key": key,
            "config": config,
            "page_obj": _paginate(request, items),
            "q": query,
            "total": len(load_collection(key)),
        },
    )


@staff_required
@require_http_methods(["GET", "POST"])
def content_create(request, collection):
    key, config = _content_config(collection)
    form = ContentForm(
        request.POST or None, collection=key, mode="create"
    )
    if request.method == "POST" and form.is_valid():
        slug = form.cleaned_data["slug"]
        if slug_exists(key, slug):
            form.add_error("slug", "A file with this slug already exists.")
        else:
            write_content(key, slug, form.build_meta(), form.cleaned_data["body"])
            messages.success(request, f"{config['singular']} “{slug}” created.")
            return redirect("superadmin:content_list", collection=key)
    return render(
        request,
        "superadmin/content/form.html",
        {
            "active": "content",
            "collection_key": key,
            "config": config,
            "form": form,
            "mode": "create",
            "item": None,
        },
    )


@staff_required
@require_http_methods(["GET", "POST"])
def content_edit(request, collection, slug):
    key, config = _content_config(collection)
    try:
        item = read_content(key, slug)
    except ContentError:
        raise Http404("Content file not found")
    if item is None:
        raise Http404("Content file not found")
    form = ContentForm(
        request.POST or None, collection=key, mode="edit", item=item
    )
    if request.method == "POST" and form.is_valid():
        write_content(key, slug, form.build_meta(), form.cleaned_data["body"])
        messages.success(request, f"{config['singular']} “{slug}” updated.")
        return redirect("superadmin:content_list", collection=key)
    return render(
        request,
        "superadmin/content/form.html",
        {
            "active": "content",
            "collection_key": key,
            "config": config,
            "form": form,
            "mode": "edit",
            "item": item,
        },
    )


@staff_required
@require_http_methods(["GET", "POST"])
def content_delete(request, collection, slug):
    key, config = _content_config(collection)
    try:
        item = read_content(key, slug)
    except ContentError:
        raise Http404("Content file not found")
    if item is None:
        raise Http404("Content file not found")
    if request.method == "POST":
        try:
            delete_content(key, slug)
        except ContentError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"{config['singular']} “{slug}” deleted.")
        return redirect("superadmin:content_list", collection=key)
    return render(
        request,
        "superadmin/confirm_delete.html",
        {
            "active": "content",
            "title": f"Delete {config['singular'].lower()}",
            "object_label": item["meta"].get("title") or slug,
            "warning": f"This removes content/{key}/{slug}.md from the site.",
            "cancel_url": reverse(
                "superadmin:content_edit", args=[key, slug]
            ),
        },
    )

@staff_required
def trade_list(request):
    """Trade log with the open/close email timestamps for each trade."""
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip().upper()
    qs = (
        Trade.objects.select_related("bot_config", "bot_config__account", "strategy")
        .order_by("-entry_time")
    )
    if q:
        qs = qs.filter(
            Q(symbol__icontains=q)
            | Q(bot_config__name__icontains=q)
            | Q(bot_config__account__name__icontains=q)
            | Q(notes__icontains=q)
        )
    if status in ("OPEN", "CLOSED"):
        qs = qs.filter(status=status)
    page_obj = _paginate(request, qs, per_page=50)
    for trade in page_obj:
        strategy = strategy_for_type(
            trade.bot_config.strategy_type if trade.bot_config_id else None
        )
        trade.strategy_slug = strategy.slug if strategy else None
        trade.chart_url = (
            reverse("trading:strategy_symbol", args=[strategy.slug, trade.symbol])
            if strategy else (
                reverse("trading:account_detail", args=[trade.bot_config.account_id])
                if trade.bot_config_id and trade.bot_config.account_id else "/"
            )
        )
    return render(request, "superadmin/trades/list.html", {
        "active": "trades",
        "q": q,
        "status": status,
        "page_obj": page_obj,
    })

