"""Filesystem-backed Markdown content for the public QuantBots.co site.

Each Markdown file starts with a simple ``key: value`` frontmatter block.
Collections live under ``content/<collection>/<slug>.md``.
"""

from __future__ import annotations

import re
from pathlib import Path

import markdown as _markdown
from django.conf import settings
from django.utils.safestring import mark_safe

CONTENT_ROOT = Path(settings.BASE_DIR) / "content"

_MD_EXTENSIONS = ["tables", "fenced_code", "sane_lists"]


def _parse_frontmatter(raw: str) -> tuple[dict, str]:
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            _, header, body = parts
            for line in header.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta, body.strip()


def render_markdown(text: str) -> str:
    html = _markdown.markdown(text or "", extensions=_MD_EXTENSIONS, output_format="html5")
    return mark_safe(html)


def _load_collection(collection: str) -> list[dict]:
    folder = CONTENT_ROOT / collection
    if not folder.exists():
        return []
    items = []
    for path in sorted(folder.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        slug = meta.get("slug") or path.stem
        item = {
            "slug": slug,
            "title": meta.get("title") or slug.replace("-", " ").title(),
            "description": meta.get("description") or meta.get("excerpt") or "",
            "excerpt": meta.get("excerpt") or meta.get("description") or "",
            "date": meta.get("date") or "",
            "category": meta.get("category") or "",
            "read_time": meta.get("read_time") or "",
            "author": meta.get("author") or "QuantBots Research",
            "meta": meta,
            "body": body,
            "html": render_markdown(body),
        }
        items.append(item)
    items.sort(key=lambda item: (item.get("date") or "", item["slug"]), reverse=True)
    return items


def load_articles() -> list[dict]:
    return _load_collection("articles")


def load_learn() -> list[dict]:
    return _load_collection("learn")


def load_alternatives() -> list[dict]:
    return _load_collection("alternatives")


def load_legal() -> list[dict]:
    return _load_collection("legal")


def get_article(slug: str) -> dict | None:
    return next((item for item in load_articles() if item["slug"] == slug), None)


def get_learn(slug: str) -> dict | None:
    return next((item for item in load_learn() if item["slug"] == slug), None)


def get_alternative(slug: str) -> dict | None:
    return next((item for item in load_alternatives() if item["slug"] == slug), None)


def get_legal(slug: str) -> dict | None:
    return next((item for item in load_legal() if item["slug"] == slug), None)


def article_categories() -> list[str]:
    seen = []
    for item in load_articles():
        cat = item.get("category")
        if cat and cat not in seen:
            seen.append(cat)
    return seen


def faq_pairs(item: dict) -> list[dict]:
    """Extract faq_q1/faq_a1 style pairs from a learn item's frontmatter."""
    meta = item.get("meta") or {}
    pairs = []
    for idx in range(1, 6):
        q = meta.get(f"faq_q{idx}")
        a = meta.get(f"faq_a{idx}")
        if q and a:
            pairs.append({"question": q, "answer": a})
    return pairs
