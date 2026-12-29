"""Post strategy cards through Buffer's GraphQL API (no X developer app needed)."""

from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Iterable, Optional

import requests

from trading.services.x_poster import CARD_SLUGS, _render_png

logger = logging.getLogger(__name__)

BUFFER_ENV = ("BUFFER_API_KEY",)
GRAPHQL_URL = "https://api.buffer.com"
UPLOAD_URL = "https://uploads.buffer.com/uploads"


class BufferError(RuntimeError):
    pass


def is_configured() -> bool:
    return bool(os.getenv("BUFFER_API_KEY", "").strip())


def _api_key() -> str:
    return os.getenv("BUFFER_API_KEY", "").strip()


def _graphql(query: str) -> dict:
    response = requests.post(
        GRAPHQL_URL,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_api_key()}",
        },
        json={"query": query},
        timeout=60,
    )
    if response.status_code >= 300:
        raise BufferError(f"Buffer API {response.status_code}: {response.text[:400]}")
    payload = response.json()
    if payload.get("errors"):
        raise BufferError(f"Buffer API error: {payload['errors']}")
    return payload.get("data") or {}


def _organization_id() -> str:
    env_org = os.getenv("BUFFER_ORGANIZATION_ID", "").strip()
    if env_org:
        return env_org
    data = _graphql("query { account { organizations { id name } } }")
    orgs = ((data.get("account") or {}).get("organizations") or [])
    if not orgs:
        raise BufferError("No Buffer organization found for this API key.")
    return str(orgs[0]["id"])


def _channel_id(organization_id: str) -> str:
    env_channel = os.getenv("BUFFER_CHANNEL_ID", "").strip()
    if env_channel:
        return env_channel
    data = _graphql(
        'query { channels(input: { organizationId: "%s" }) '
        "{ id name displayName service } }" % organization_id
    )
    channels = data.get("channels") or []
    for channel in channels:
        service = str(channel.get("service") or "").lower()
        display = str(channel.get("displayName") or channel.get("name") or "").lower()
        if service in ("twitter", "x") or "quantbots" in display:
            return str(channel["id"])
    if channels:
        return str(channels[0]["id"])
    raise BufferError("No Buffer channel found; connect @quantbotsco in Buffer first.")


def _upload_asset(png_path: Path, organization_id: str) -> str:
    raw = png_path.read_bytes()
    metadata = (
        f"filename {base64.b64encode(png_path.name.encode()).decode()},"
        f"organizationId {base64.b64encode(organization_id.encode()).decode()}"
    )
    response = requests.post(
        UPLOAD_URL,
        headers={
            "Authorization": f"Bearer {_api_key()}",
            "Tus-Resumable": "1.0.0",
            "Content-Type": "application/offset+octet-stream",
            "Upload-Length": str(len(raw)),
            "Upload-Metadata": metadata,
        },
        data=raw,
        timeout=120,
    )
    if response.status_code >= 300:
        raise BufferError(
            f"Buffer upload failed for {png_path.name}: {response.status_code} {response.text[:400]}"
        )
    asset = response.json()
    asset_id = asset.get("id")
    if not asset_id:
        raise BufferError(f"Buffer upload returned no asset id for {png_path.name}")
    return str(asset_id)


def _create_post(channel_id: str, text: str, asset_ids: list[str]) -> dict:
    assets = ", ".join('{ image: { id: "%s" } }' % aid for aid in asset_ids)
    query = (
        "mutation { createPost(input: { "
        f"text: {json.dumps(text)}, "
        f'channelId: "{channel_id}", '
        "schedulingType: automatic, mode: addToQueue, "
        f"assets: [{assets}] "
        "}) { ... on PostActionSuccess { post { id text } } "
        "... on MutationError { message } } }"
    )
    data = _graphql(query)
    result = data.get("createPost") or {}
    if result.get("message"):
        raise BufferError(f"Buffer post error: {result['message']}")
    return result


def post_strategy_cards_buffer(
    slugs: Optional[Iterable[str]] = None,
    text: Optional[str] = None,
) -> dict:
    if not is_configured():
        return {"posted": False, "provider": "buffer", "reason": "BUFFER_API_KEY is not configured"}
    slugs = tuple(slugs or CARD_SLUGS)
    out_dir = Path(tempfile.mkdtemp(prefix="quantbots-buffer-"))
    try:
        organization_id = _organization_id()
        channel_id = _channel_id(organization_id)
        asset_ids = []
        for slug in slugs:
            png = _render_png(slug, out_dir)
            asset_ids.append(_upload_asset(png, organization_id))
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
        result = _create_post(channel_id, tweet_text, asset_ids)
        logger.info("Queued strategy cards via Buffer: %s", result)
        return {
            "posted": True,
            "provider": "buffer",
            "channel_id": channel_id,
            "asset_ids": asset_ids,
            "result": result,
        }
    finally:
        import shutil

        shutil.rmtree(out_dir, ignore_errors=True)
