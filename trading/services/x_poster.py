"""Post strategy cards to X (Twitter) using the official API and OAuth 1.0a."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable, List, Optional

from django.conf import settings

from trading.card_image import render_strategy_card_svg
from trading.strategy_catalog import all_strategies, get_strategy

logger = logging.getLogger(__name__)

CARD_SLUGS = ("stddev", "renko", "multitime")
X_ENV = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")


def is_configured() -> bool:
    return all(os.getenv(name, "").strip() for name in X_ENV)


def _render_png(slug: str, out_dir: Path) -> Path:
    from trading.views import _collect_strategy_stats

    strategy = get_strategy(slug)
    if strategy is None:
        raise ValueError(f"Unknown strategy: {slug}")
    stats = _collect_strategy_stats([strategy])[strategy.slug]
    svg_path = out_dir / f"{slug}.svg"
    png_path = out_dir / f"{slug}.png"
    svg_path.write_text(render_strategy_card_svg(strategy, stats), encoding="utf-8")

    chrome = next(
        (p for p in ("google-chrome", "chromium", "chromium-browser") if shutil.which(p)),
        None,
    )
    if chrome:
        subprocess.run(
            [
                chrome,
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--hide-scrollbars",
                "--force-device-scale-factor=2",
                "--virtual-time-budget=1200",
                "--window-size=520,720",
                f"--screenshot={png_path}",
                f"file://{svg_path}",
            ],
            check=True,
            capture_output=True,
            timeout=90,
        )
    else:
        convert = shutil.which("convert")
        if not convert:
            raise RuntimeError("No Chrome or ImageMagick available to render the card.")
        subprocess.run(
            [convert, "-density", "192", str(svg_path), str(png_path)],
            check=True,
            capture_output=True,
            timeout=90,
        )
    if not png_path.exists() or png_path.stat().st_size == 0:
        raise RuntimeError(f"Could not render card PNG for {slug}")
    return png_path


def render_card_png(slug: str, out_dir: Optional[Path] = None) -> Path:
    """Render one strategy card to PNG, returning the file path."""
    target = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="quantbots-x-"))
    target.mkdir(parents=True, exist_ok=True)
    return _render_png(slug, target)


def _upload_media(oauth, png_path: Path) -> str:
    with png_path.open("rb") as fh:
        response = oauth.post(
            "https://upload.twitter.com/1.1/media/upload.json",
            files={"media": (png_path.name, fh, "image/png")},
            data={"media_category": "tweet_image"},
            timeout=60,
        )
    if response.status_code >= 300:
        raise RuntimeError(f"Media upload failed for {png_path.name}: {response.status_code} {response.text[:300]}")
    media_id = response.json().get("media_id_string")
    if not media_id:
        raise RuntimeError(f"Media upload returned no media_id for {png_path.name}")
    return str(media_id)


def post_strategy_cards(
    slugs: Optional[Iterable[str]] = None,
    text: Optional[str] = None,
) -> dict:
    """Render the requested cards and post one tweet with all images."""
    if not is_configured():
        return {"posted": False, "reason": "X API credentials are not configured"}
    from requests_oauthlib import OAuth1Session

    slugs = tuple(slugs or CARD_SLUGS)
    out_dir = Path(tempfile.mkdtemp(prefix="quantbots-x-"))
    pngs: List[Path] = []
    try:
        for slug in slugs:
            pngs.append(_render_png(slug, out_dir))
        oauth = OAuth1Session(
            os.getenv("X_API_KEY", "").strip(),
            client_secret=os.getenv("X_API_SECRET", "").strip(),
            resource_owner_key=os.getenv("X_ACCESS_TOKEN", "").strip(),
            resource_owner_secret=os.getenv("X_ACCESS_SECRET", "").strip(),
        )
        media_ids = [_upload_media(oauth, path) for path in pngs]
        if text:
            tweet_text = text
        elif len(slugs) == 1:
            from trading.social_copy import caption_for

            tweet_text = caption_for(slugs[0])
        else:
            tweet_text = (
                "Live strategy snapshot — Ai Standard Deviation Regression, Ai Renko + HTF VWAP "
                "and Ai Multi-Timeframe Trend.\n\nhttps://www.quantbots.co/strategies/\n\n"
                "#crypto #trading #quant"
            )
        response = oauth.post(
            "https://api.twitter.com/2/tweets",
            json={"text": tweet_text, "media": {"media_ids": media_ids}},
            timeout=60,
        )
        if response.status_code >= 300:
            raise RuntimeError(f"Tweet failed: {response.status_code} {response.text[:500]}")
        payload = response.json()
        logger.info("Posted strategy cards to X: %s", payload)
        return {"posted": True, "tweet": payload, "media_ids": media_ids, "cards": [p.name for p in pngs]}
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
