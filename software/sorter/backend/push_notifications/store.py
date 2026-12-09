"""The machine's push key and the devices that asked to be told, plus sending
to them."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import local_state
from secrets_crypto import decrypt_str, encrypt_str

from . import webpush

# What a device can switch on and off.
EVENTS = ("incident", "bin_full", "stopped", "feeder_empty")

_TTL_S = 6 * 3600
# The push service no longer knows the subscription.
_GONE = (404, 410)

_lock = threading.RLock()
_log = logging.getLogger(__name__)


def privateKey() -> str:
    """The key that identifies this machine to push services. A subscription is
    bound to it, so it is made once and kept."""
    with _lock:
        stored = local_state.get_push_vapid_key()
        if stored:
            return decrypt_str(stored)
        key = webpush.newPrivateKeyText()
        local_state.set_push_vapid_key(encrypt_str(key))
        return key


def publicKey() -> str:
    return webpush.b64encode(webpush.publicBytes(webpush.privateKeyFromText(privateKey()).public_key()))


def subscriptions() -> list[dict[str, Any]]:
    return local_state.get_push_subscriptions()


def find(endpoint: str) -> dict[str, Any] | None:
    return next((s for s in subscriptions() if s["endpoint"] == endpoint), None)


def save(endpoint: str, p256dh: str, auth: str, events: dict[str, bool]) -> dict[str, Any]:
    """Add a device, or change what an existing one is told."""
    entry = {
        "endpoint": endpoint,
        "p256dh": p256dh,
        "auth": auth,
        "events": {name: bool(events.get(name, True)) for name in EVENTS},
        "updated_at": time.time(),
    }
    with _lock:
        others = [s for s in subscriptions() if s["endpoint"] != endpoint]
        local_state.set_push_subscriptions([*others, entry])
    return entry


def remove(endpoint: str) -> None:
    with _lock:
        local_state.set_push_subscriptions([s for s in subscriptions() if s["endpoint"] != endpoint])


def deliver(subscription: dict[str, Any], message: dict[str, Any]) -> bool:
    try:
        status = webpush.send(subscription, message, privateKey(), ttl_s=_TTL_S)
    except Exception as exc:
        _log.warning("push: could not send: %s", exc)
        return False
    if status in _GONE:
        remove(subscription["endpoint"])
        return False
    if not 200 <= status < 300:
        _log.warning("push: the push service answered %s", status)
        return False
    return True


def notify(event: str, message: dict[str, Any], *, unless: str | None = None) -> None:
    """Tell every device that wants ``event``. ``unless`` names an event whose
    own message already says it: a device that gets that one is left out."""
    for subscription in subscriptions():
        wanted = subscription.get("events", {})
        if wanted.get(event) and not (unless and wanted.get(unless)):
            deliver(subscription, message)
