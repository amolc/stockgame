"""Forms for the Super Admin panel."""

import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone

from trading.models import Strategy, TradingAccount

from .collections import CONTENT_COLLECTIONS

User = get_user_model()

INPUT_CLASS = (
    "w-full rounded-lg border border-slate-700 bg-[#0d1117] px-3 py-2 text-sm "
    "text-slate-100 placeholder-slate-500 focus:border-orange-500 focus:outline-none "
    "focus:ring-1 focus:ring-orange-500/40"
)
CHECK_CLASS = (
    "h-4 w-4 rounded border-slate-600 bg-[#0d1117] text-orange-500 "
    "focus:ring-orange-500/40"
)


class AdminFormMixin:
    """Apply the panel's Tailwind styling to every widget."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                css = CHECK_CLASS
            elif isinstance(widget, forms.Textarea):
                css = INPUT_CLASS
                widget.attrs.setdefault("rows", 8)
            else:
                css = INPUT_CLASS
            existing = widget.attrs.get("class", "")
            widget.attrs["class"] = f"{existing} {css}".strip()


class AdminUserCreateForm(AdminFormMixin, UserCreationForm):
    """Create a user from the panel, including staff/superuser flags."""

    is_active = forms.BooleanField(required=False, initial=True)
    is_staff = forms.BooleanField(required=False, initial=True)
    is_superuser = forms.BooleanField(required=False, initial=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = (
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "is_superuser",
        )


class AdminUserEditForm(AdminFormMixin, forms.ModelForm):
    """Edit a user and optionally reset their password."""

    new_password1 = forms.CharField(
        label="New password",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave both password fields blank to keep the current password.",
    )
    new_password2 = forms.CharField(
        label="Confirm new password",
        required=False,
        widget=forms.PasswordInput(render_value=False),
    )

    class Meta:
        model = User
        fields = (
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "is_superuser",
        )

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("new_password1")
        p2 = cleaned.get("new_password2")
        if p1 or p2:
            if p1 != p2:
                self.add_error("new_password2", "The two password fields did not match.")
            elif p1:
                try:
                    validate_password(p1)
                except ValidationError as exc:
                    self.add_error("new_password1", exc)
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        new_password = self.cleaned_data.get("new_password1")
        if new_password:
            user.set_password(new_password)
        if commit:
            user.save()
        return user


class StrategyForm(AdminFormMixin, forms.ModelForm):
    """Create/edit a public strategy. JSON list fields accept raw JSON."""

    class Meta:
        model = Strategy
        fields = (
            "slug",
            "name",
            "short_name",
            "tagline",
            "timeframe",
            "icon",
            "accent",
            "description",
            "strategy_types",
            "indicators",
            "entry_long",
            "entry_short",
            "exits",
            "risk",
            "params",
            "is_active",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
        }
        help_texts = {
            "strategy_types": 'JSON list of BotConfig.strategy_type values, e.g. ["stddev"].',
            "indicators": "JSON list of strings.",
            "entry_long": "JSON list of strings.",
            "entry_short": "JSON list of strings.",
            "exits": "JSON list of strings.",
            "risk": "JSON list of strings.",
            "params": 'JSON list of [name, description] pairs, e.g. [["chunk_size", "..."]]',
        }


class AccountFormMixin(AdminFormMixin):
    """Shared create/edit behaviour for trading accounts."""

    def apply_secrets(self, account, commit=True):
        pairs = (
            ("api_secret", "set_api_secret"),
            ("demo_api_secret", "set_demo_api_secret"),
            ("live_api_secret", "set_live_api_secret"),
        )
        for field, setter in pairs:
            value = self.cleaned_data.get(field, "") or ""
            if value.strip():
                getattr(account, setter)(value.strip())
        if commit:
            account.save()
        return account


class AccountCreateForm(AccountFormMixin, forms.ModelForm):
    api_secret = forms.CharField(
        label="API secret", required=False, widget=forms.PasswordInput(render_value=False)
    )
    demo_api_secret = forms.CharField(
        label="Demo API secret", required=False, widget=forms.PasswordInput(render_value=False)
    )
    live_api_secret = forms.CharField(
        label="Live API secret", required=False, widget=forms.PasswordInput(render_value=False)
    )
    seed_symbols = forms.BooleanField(
        label="Create the 6 default symbol bots",
        required=False,
        initial=True,
    )

    class Meta:
        model = TradingAccount
        fields = (
            "name",
            "user",
            "environment",
            "market",
            "leverage",
            "portfolio_margin",
            "is_strategy_source",
            "is_active",
            "api_key",
            "demo_api_key",
            "live_api_key",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].required = False
        self.fields["user"].empty_label = "— No owner —"
        self.fields["user"].queryset = User.objects.order_by("username")

    def save(self, commit=True):
        account = super().save(commit=False)
        if commit:
            account.save()
            self.apply_secrets(account, commit=True)
            if self.cleaned_data.get("seed_symbols"):
                account.ensure_default_bots()
        return account


class AccountEditForm(AccountFormMixin, forms.ModelForm):
    api_secret = forms.CharField(
        label="API secret",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing secret.",
    )
    demo_api_secret = forms.CharField(
        label="Demo API secret",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing secret.",
    )
    live_api_secret = forms.CharField(
        label="Live API secret",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the existing secret.",
    )

    class Meta:
        model = TradingAccount
        fields = (
            "name",
            "user",
            "environment",
            "market",
            "leverage",
            "portfolio_margin",
            "is_strategy_source",
            "is_active",
            "api_key",
            "demo_api_key",
            "live_api_key",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].required = False
        self.fields["user"].empty_label = "— No owner —"
        self.fields["user"].queryset = User.objects.order_by("username")

    def save(self, commit=True):
        account = super().save(commit=False)
        if commit:
            account.save()
            self.apply_secrets(account, commit=True)
        return account


_KNOWN_META_FIELDS = (
    "title",
    "description",
    "excerpt",
    "date",
    "category",
    "read_time",
    "author",
)


class ContentForm(AdminFormMixin, forms.Form):
    """Create/edit a Markdown content file in one of the public collections."""

    slug = forms.CharField(
        max_length=120,
        required=False,
        help_text="URL slug, e.g. my-new-article. Lowercase letters, numbers and hyphens.",
    )
    title = forms.CharField(max_length=200)
    description = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Meta description used for SEO and listing cards.",
    )
    excerpt = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        input_formats=["%Y-%m-%d"],
    )
    category = forms.CharField(max_length=80, required=False)
    read_time = forms.CharField(max_length=40, required=False)
    author = forms.CharField(max_length=120, required=False)
    body = forms.CharField(
        label="Markdown body",
        widget=forms.Textarea(attrs={"rows": 24}),
        help_text="Markdown is rendered to HTML on the public site.",
    )
    extra = forms.CharField(
        required=False,
        label="Additional frontmatter",
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text="One key: value per line. Preserves things like faq_q1 / faq_a1.",
    )

    def __init__(self, *args, collection, mode="create", item=None, **kwargs):
        self.collection = collection
        self.mode = mode
        config = CONTENT_COLLECTIONS[collection]
        initial = dict(kwargs.pop("initial", {}) or {})

        if item is not None:
            meta = item.get("meta") or {}
            for field in _KNOWN_META_FIELDS:
                if field in config["fields"]:
                    initial.setdefault(field, meta.get(field, ""))
            initial.setdefault("date", meta.get("date", ""))
            initial.setdefault("body", item.get("body", ""))
            extra_lines = [
                f"{key}: {value}"
                for key, value in meta.items()
                if key not in _KNOWN_META_FIELDS and value
            ]
            initial.setdefault("extra", "\n".join(extra_lines))

        super().__init__(*args, initial=initial, **kwargs)

        allowed = set(config["fields"])
        if mode == "create":
            allowed.add("slug")
        else:
            self.fields.pop("slug", None)
        for name in list(self.fields):
            if name not in allowed:
                del self.fields[name]

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip().lower()
        if not slug:
            raise ValidationError("Slug is required.")
        if not re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", slug):
            raise ValidationError(
                "Slug must be lowercase letters, numbers and hyphens, e.g. my-article."
            )
        return slug

    def clean_date(self):
        value = self.cleaned_data.get("date")
        return value or timezone.localdate()

    def clean_extra(self):
        raw = self.cleaned_data.get("extra") or ""
        data = {}
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" not in line:
                raise ValidationError("Each line must be in key: value format.")
            key, value = line.split(":", 1)
            key = key.strip().lower()
            if not re.match(r"^[a-z0-9_]+$", key):
                raise ValidationError(
                    f"Invalid frontmatter key “{key}”. Use letters, numbers and underscores."
                )
            data[key] = value.strip().strip('"').strip("'")
        return data

    def build_meta(self) -> dict:
        """Assemble the ordered frontmatter dict for the Markdown file."""
        data = self.cleaned_data
        meta: dict[str, str] = {}
        for field in _KNOWN_META_FIELDS:
            if field not in self.fields:
                continue
            value = data.get(field)
            if field == "date" and value:
                value = value.isoformat()
            if value:
                meta[field] = value
        for key, value in (data.get("extra") or {}).items():
            if key not in meta and value:
                meta[key] = value
        return meta
