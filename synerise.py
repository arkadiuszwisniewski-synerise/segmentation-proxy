"""Minimal Synerise Analytics client — just what the proxy needs to run live.

Two calls only:
  * authenticate:  exchange an API key for a short-lived Bearer JWT,
  * create_segmentation:  POST a segmentation payload, read back its UUID.

The API key is never stored here — it is passed in per call by the caller (the
app keeps it only in the Streamlit session, never on disk). Segment payloads are
built in ``proxy.build_segment_payload``; this module only talks to the API.

Verified contract (workspace API, ``api-version: 4.4``):
  * Auth:   POST /uauth/v2/auth/login/profile   {"apiKey": ...} -> {"token": jwt}
  * Create: POST /analytics/profiles/segmentations             -> "<uuid>" (201)
"""

from __future__ import annotations

import os
from typing import Any

import requests

API_BASE = os.environ.get("SYNERISE_API_BASE", "https://api.synerise.com")
API_VERSION = "4.4"
_TIMEOUT = 30


class SyneriseError(RuntimeError):
    """Raised when the API returns an unexpected status."""


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "api-version": API_VERSION,
        "content-type": "application/json",
        "accept": "application/json",
    }


def authenticate(api_key: str, timeout: int = _TIMEOUT) -> str:
    """Exchange an API key for a Bearer JWT (valid ~60 min).

    The bare API key is NOT a Bearer token — it must be exchanged first.
    """
    resp = requests.post(
        f"{API_BASE}/uauth/v2/auth/login/profile",
        json={"apiKey": api_key},
        headers={"api-version": API_VERSION, "content-type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise SyneriseError(f"Auth failed ({resp.status_code}): {resp.text[:300]}")
    token = resp.json().get("token")
    if not token:
        raise SyneriseError(f"Auth response had no token: {resp.text[:300]}")
    return token


def create_segmentation(
    token: str, payload: dict[str, Any], timeout: int = _TIMEOUT
) -> str:
    """Create a segmentation; return its new UUID."""
    resp = requests.post(
        f"{API_BASE}/analytics/profiles/segmentations",
        json=payload,
        headers=_headers(token),
        timeout=timeout,
    )
    if resp.status_code != 201:
        raise SyneriseError(f"Create failed ({resp.status_code}): {resp.text[:500]}")
    try:
        return resp.json()  # body is the bare quoted UUID
    except ValueError:
        return resp.text.strip().strip('"')
