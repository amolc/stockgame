"""Shared sidebar data for the Super Admin panel."""

from trading.content import load_collection
from trading.models import ContactInquiry

from .collections import CONTENT_COLLECTIONS


def panel(request):
    if not request.path.startswith("/superadmin/"):
        return {}
    collections = []
    for key, config in CONTENT_COLLECTIONS.items():
        collections.append(
            {
                "key": key,
                "label": config["label"],
                "icon": config["icon"],
                "count": len(load_collection(key)),
            }
        )
    return {
        "sa_unhandled_count": ContactInquiry.objects.filter(is_handled=False).count(),
        "sa_content_collections": collections,
    }
