"""Browser push notifications: a device subscribes here and picks which events
it is told about (push_notifications/)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from push_notifications import store

router = APIRouter()


class SubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class Subscription(BaseModel):
    endpoint: str
    keys: SubscriptionKeys


class SubscribePayload(BaseModel):
    subscription: Subscription
    events: dict[str, bool] = {}


class EndpointPayload(BaseModel):
    endpoint: str


class PublicKeyResponse(BaseModel):
    public_key: str


class PushStatusResponse(BaseModel):
    subscribed: bool
    events: dict[str, bool]


def _status(entry: dict | None) -> PushStatusResponse:
    if entry is None:
        return PushStatusResponse(subscribed=False, events={name: True for name in store.EVENTS})
    return PushStatusResponse(subscribed=True, events=entry["events"])


@router.get("/api/push/public-key", response_model=PublicKeyResponse)
def public_key() -> PublicKeyResponse:
    return PublicKeyResponse(public_key=store.publicKey())


# POST, so the device's push address stays out of URLs and request logs.
@router.post("/api/push/status", response_model=PushStatusResponse)
def status(payload: EndpointPayload) -> PushStatusResponse:
    return _status(store.find(payload.endpoint))


@router.post("/api/push/subscribe", response_model=PushStatusResponse)
def subscribe(payload: SubscribePayload) -> PushStatusResponse:
    sub = payload.subscription
    if not sub.endpoint.startswith("https://"):
        raise HTTPException(400, "A push endpoint is an https:// address.")
    return _status(store.save(sub.endpoint, sub.keys.p256dh, sub.keys.auth, payload.events))


@router.post("/api/push/unsubscribe", response_model=PushStatusResponse)
def unsubscribe(payload: EndpointPayload) -> PushStatusResponse:
    store.remove(payload.endpoint)
    return _status(None)


@router.post("/api/push/test")
def send_test(payload: EndpointPayload) -> dict[str, bool]:
    entry = store.find(payload.endpoint)
    if entry is None:
        raise HTTPException(404, "This device is not subscribed.")
    message = {"title": "Sorter: test", "body": "Notifications work on this device.", "tag": "test"}
    if not store.deliver(entry, message):
        raise HTTPException(502, "The push service did not take the message. See the backend log.")
    return {"ok": True}
