"""Staff-only access helpers for the Super Admin panel."""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied


def is_superadmin(user) -> bool:
    """True when the user may use the Super Admin panel."""
    return bool(
        user
        and user.is_authenticated
        and (user.is_staff or user.is_superuser)
    )


def staff_required(view_func):
    """Gate a view behind an authenticated staff/superuser session."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        user = getattr(request, "user", None)
        if not getattr(user, "is_authenticated", False):
            return redirect_to_login(
                request.get_full_path(), login_url="superadmin:login"
            )
        if not is_superadmin(user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return _wrapped
