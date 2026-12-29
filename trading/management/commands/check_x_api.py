from django.core.management.base import BaseCommand

from trading.services.x_poster import X_ENV, is_configured
import os


class Command(BaseCommand):
    help = "Verify X/Twitter API credentials and show the authenticated account."

    def handle(self, *args, **options):
        if not is_configured():
            missing = [name for name in X_ENV if not os.getenv(name, "").strip()]
            self.stderr.write(self.style.ERROR(f"Missing: {', '.join(missing)}"))
            return
        from requests_oauthlib import OAuth1Session

        oauth = OAuth1Session(
            os.getenv("X_API_KEY", "").strip(),
            client_secret=os.getenv("X_API_SECRET", "").strip(),
            resource_owner_key=os.getenv("X_ACCESS_TOKEN", "").strip(),
            resource_owner_secret=os.getenv("X_ACCESS_SECRET", "").strip(),
        )
        response = oauth.get("https://api.twitter.com/2/users/me", timeout=30)
        if response.status_code >= 300:
            self.stderr.write(
                self.style.ERROR(f"X API check failed: {response.status_code} {response.text[:500]}")
            )
            return
        data = response.json().get("data") or {}
        self.stdout.write(self.style.SUCCESS("X API credentials are valid."))
        self.stdout.write(f"Username: @{data.get('username', '?')}")
        self.stdout.write(f"Name: {data.get('name', '?')}")
        self.stdout.write(f"User ID: {data.get('id', '?')}")
        self.stdout.write("Ensure the app's User authentication settings allow Read and Write.")
