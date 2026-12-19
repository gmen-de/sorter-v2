"""Making a sorting profile on Hive from the machine.

A machine's own token only reads and applies profiles; making one takes a Hive
API key with profile write access (Hive, Settings, API keys), which the
operator saves with the Hive target in the machine's settings
(``profile_api_key``). This is the small part of Hive's API a machine needs:
the names the person has, a draft's preview, and saving a new profile.
"""

from __future__ import annotations

from typing import Any, Optional

import requests

from local_state import get_hive_config

TIMEOUT_S = 60


class HiveProfileError(Exception):
    """Hive refused, or could not be reached. ``message`` is for the operator."""

    def __init__(self, message: str, *, no_key: bool = False):
        super().__init__(message)
        self.message = message
        self.no_key = no_key


def writeTarget() -> dict[str, Any]:
    """The Hive the machine uses, with the key it makes profiles with:
    {"url", "key", "id", "name"}. Raises HiveProfileError with what is
    missing."""
    config = get_hive_config() or {}
    targets = [
        t
        for t in config.get("targets", [])
        if isinstance(t, dict) and t.get("enabled", True) and t.get("url") and t.get("api_token")
    ]
    if not targets:
        raise HiveProfileError("This machine is not linked to a Hive.", no_key=True)
    primary = config.get("primary_target_id")
    target = next((t for t in targets if t.get("id") == primary), targets[0])
    key = target.get("profile_api_key")
    if not isinstance(key, str) or not key.strip():
        raise HiveProfileError(
            "Making a profile on Hive takes an API key with profile write access. "
            "Add one to this Hive in the settings.",
            no_key=True,
        )
    return {"url": str(target["url"]).rstrip("/"), "key": key.strip(), "id": target["id"], "name": target.get("name")}


def hasWriteKey() -> bool:
    try:
        writeTarget()
    except HiveProfileError:
        return False
    return True


def _request(target: dict[str, Any], method: str, path: str, body: Optional[dict[str, Any]] = None) -> Any:
    try:
        response = requests.request(
            method,
            f"{target['url']}{path}",
            headers={"Authorization": f"Bearer {target['key']}"},
            json=body,
            timeout=TIMEOUT_S,
        )
    except requests.RequestException as exc:
        raise HiveProfileError(f"Could not reach Hive: {exc}") from exc
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code >= 400:
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("error") or "")
            problems = data.get("details")
            if isinstance(problems, list) and problems:
                detail += " (" + "; ".join(str(p) for p in problems[:5]) + ")"
        if response.status_code in (401, 403):
            raise HiveProfileError(
                detail or "Hive refused the API key. It needs the profile read and write scopes.", no_key=True
            )
        raise HiveProfileError(detail or f"Hive answered HTTP {response.status_code}.")
    return data


def profileNames(target: dict[str, Any]) -> set[str]:
    """The names of the profiles the key's owner has."""
    data = _request(target, "GET", "/api/profiles?scope=mine")
    items = data.get("profiles") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return set()
    return {str(p["name"]) for p in items if isinstance(p, dict) and p.get("name")}


def createProfile(target: dict[str, Any], document: dict[str, Any], change_note: str) -> dict[str, Any]:
    """Save the document as a new private profile. Returns Hive's profile with
    its first version."""
    problems = _request(target, "POST", "/api/profiles/preview", document)
    if isinstance(problems, dict) and problems.get("problems"):
        raise HiveProfileError("Hive found problems in the profile: " + "; ".join(str(p) for p in problems["problems"][:5]))
    created = _request(target, "POST", "/api/profiles", {**document, "change_note": change_note})
    if not isinstance(created, dict) or not created.get("id"):
        raise HiveProfileError("Hive did not return the new profile.")
    return created
