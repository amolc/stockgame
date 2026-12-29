"""Registry for the filesystem-backed content collections managed by the panel."""

CONTENT_COLLECTIONS = {
    "articles": {
        "label": "Articles",
        "singular": "Article",
        "icon": "fa-newspaper",
        "public_prefix": "/articles/",
        "fields": (
            "title",
            "description",
            "excerpt",
            "date",
            "category",
            "read_time",
            "author",
            "body",
            "extra",
        ),
    },
    "learn": {
        "label": "Learn",
        "singular": "Learn article",
        "icon": "fa-graduation-cap",
        "public_prefix": "/learn/",
        "fields": (
            "title",
            "description",
            "excerpt",
            "date",
            "category",
            "read_time",
            "author",
            "body",
            "extra",
        ),
    },
    "alternatives": {
        "label": "Alternatives",
        "singular": "Comparison",
        "icon": "fa-scale-balanced",
        "public_prefix": "/alternatives/",
        "fields": (
            "title",
            "description",
            "excerpt",
            "date",
            "category",
            "read_time",
            "author",
            "body",
            "extra",
        ),
    },
    "legal": {
        "label": "Legal",
        "singular": "Legal page",
        "icon": "fa-scale-balanced",
        "public_prefix": "/legal/",
        "fields": (
            "title",
            "description",
            "date",
            "body",
            "extra",
        ),
    },
}


def get_collection(slug: str):
    """Return (key, config) or (None, None)."""
    config = CONTENT_COLLECTIONS.get(slug)
    if config is None:
        return None, None
    return slug, config
