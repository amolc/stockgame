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


# --------------------------------------------------------------------------- #
# Super Admin write helpers
# --------------------------------------------------------------------------- #
COLLECTIONS = ("articles", "learn", "alternatives", "legal")

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ContentError(ValueError):
    """Raised when an admin content operation is invalid."""


def collection_dir(collection: str) -> Path:
    if collection not in COLLECTIONS:
        raise ContentError(f"Unknown content collection: {collection}")
    return CONTENT_ROOT / collection


def content_path(collection: str, slug: str) -> Path:
    if not slug or not _SLUG_RE.match(slug):
        raise ContentError(
            "Slug must be lowercase letters, numbers and hyphens (e.g. my-article)."
        )
    return collection_dir(collection) / f"{slug}.md"


def slug_exists(collection: str, slug: str) -> bool:
    return content_path(collection, slug).exists()


def load_collection(collection: str) -> list[dict]:
    """Return parsed items for a collection (used by the admin panel)."""
    collection_dir(collection)  # validates the collection name
    return _load_collection(collection)


def read_content(collection: str, slug: str) -> dict | None:
    """Read one Markdown file back as ``{meta, body, slug}`` or ``None``."""
    path = content_path(collection, slug)
    if not path.exists():
        return None
    meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
    return {"slug": slug, "meta": meta, "body": body}


def write_content(collection: str, slug: str, meta: dict, body: str) -> Path:
    """Write a Markdown file with ``key: value`` frontmatter."""
    path = content_path(collection, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    for key, value in meta.items():
        clean_key = str(key).strip().lower()
        if not re.match(r"^[a-z0-9_]+$", clean_key):
            continue
        text = " ".join(str(value or "").split()).strip()
        if not text:
            continue
        lines.append(f"{clean_key}: {text}")
    lines.append("---")
    lines.append("")
    lines.append((body or "").strip())
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def delete_content(collection: str, slug: str) -> bool:
    """Delete a Markdown file. Returns True when a file was removed."""
    path = content_path(collection, slug)
    if not path.exists():
        return False
    path.unlink()
    return True
