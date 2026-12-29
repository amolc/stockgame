"""Middleware that keeps private app routes out of search indexes."""

APP_NOINDEX_PREFIXES = (
    "/accounts/",
    "/bots/",
    "/compare/",
    "/api/",
    "/strategy-dashboard/",
    "/superadmin/",
)
APP_NOINDEX_EXACT = {"/login/", "/signup/"}


class AppNoIndexMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path or "/"
        if path in APP_NOINDEX_EXACT or path.startswith(APP_NOINDEX_PREFIXES):
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response
