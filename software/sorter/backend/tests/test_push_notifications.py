from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi import FastAPI
from fastapi.testclient import TestClient

from push_notifications import store, watcher, webpush
from server.routers import push


def test_encrypt_matches_the_rfc_8291_example() -> None:
    body = webpush.encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        sender_key=webpush.privateKeyFromText("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
        salt=webpush.b64decode("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert webpush.b64encode(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
        "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_the_vapid_token_is_signed_by_the_machine_key() -> None:
    private = webpush.newPrivateKeyText()
    header = webpush.vapidHeader("https://push.example.net/send/abc", private, now=1000.0)
    token, public = header.removeprefix("vapid t=").split(", k=")
    head, claims, signature = token.split(".")
    assert json.loads(webpush.b64decode(claims))["aud"] == "https://push.example.net"
    raw = webpush.b64decode(signature)
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.b64decode(public))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def _snap(running=False, incident=None, error=None, full=(), feeder_ch2=None, restart_dry=False):
    return watcher.Snapshot(
        running=running,
        incident=incident,
        hardware_error=error,
        full_bins=set(full),
        feeder_ch2_state=feeder_ch2,
        restart_on_dry_hopper=restart_dry,
    )


def _card(recovery: str | None = None) -> dict:
    card = {"kind": "exit_stuck", "subject": "C4", "since": 1.0, "title": "Stuck", "todo": "Take it off."}
    if recovery:
        card["recovery"] = {"state": recovery}
    return card


def test_an_incident_is_told_once_after_it_has_waited() -> None:
    d = watcher.Detector()
    assert d.observe(0, _snap(incident=_card())) == []
    assert [n.event for n in d.observe(9, _snap(incident=_card()))] == ["incident"]
    assert d.observe(20, _snap(incident=_card())) == []


def test_an_incident_the_machine_is_working_on_waits_until_it_gives_up() -> None:
    d = watcher.Detector()
    assert d.observe(0, _snap(incident=_card("running"))) == []
    assert d.observe(60, _snap(incident=_card("running"))) == []
    assert d.observe(61, _snap(incident=_card("failed"))) == []
    assert len(d.observe(70, _snap(incident=_card("failed")))) == 1


def test_a_stop_by_itself_is_told_and_the_operators_pause_is_not() -> None:
    d = watcher.Detector()
    d.observe(0, _snap(running=True))
    d.observe(2, _snap())
    assert [n.title for n in d.observe(8, _snap())] == ["Sorting stopped"]

    d.observe(100, _snap(running=True))
    d.operatorStopped(101)
    d.observe(102, _snap())
    assert d.observe(110, _snap()) == []


def test_a_hardware_error_is_the_only_message_about_that_stop() -> None:
    d = watcher.Detector()
    d.observe(0, _snap(running=True))
    error = {"title": "Control board link lost", "message": "Home the machine."}
    assert [n.title for n in d.observe(2, _snap(error=error))] == ["Control board link lost"]
    assert d.observe(20, _snap(error=error)) == []


def test_a_stop_for_an_incident_is_left_to_the_incident_message() -> None:
    d = watcher.Detector()
    d.observe(0, _snap(running=True))
    d.observe(2, _snap(incident=_card()))
    stop = [n for n in d.observe(12, _snap(incident=_card())) if n.event == "stopped"]
    assert [n.unless for n in stop] == ["incident"]


def test_only_newly_full_bins_are_told() -> None:
    d = watcher.Detector()
    assert d.observe(0, _snap(full=[(0, 0, 0)])) == []
    notices = d.observe(2, _snap(full=[(0, 0, 0), (1, 2, 3)]))
    assert [(n.title, n.body) for n in notices] == [("Bin full", "Layer 2, section 3, bin 4")]
    # Emptied and filled again counts as new.
    d.observe(4, _snap())
    assert len(d.observe(6, _snap(full=[(0, 0, 0)]))) == 1


def test_a_hopper_empty_for_5_minutes_is_told_once() -> None:
    d = watcher.Detector()
    assert d.observe(0, _snap(feeder_ch2=("empty", 0))) == []
    assert d.observe(299, _snap(feeder_ch2=("empty", 0))) == []
    notices = d.observe(300, _snap(feeder_ch2=("empty", 0)))
    assert [(n.event, n.title) for n in notices] == [("feeder_empty", "Hopper empty")]
    # Still empty: not told again.
    assert d.observe(301, _snap(feeder_ch2=("empty", 0))) == []
    # A piece arrives (state leaves "empty"), then it runs dry again: told again.
    d.observe(302, _snap(feeder_ch2=("advancing", 302)))
    d.observe(303, _snap(feeder_ch2=("empty", 303)))
    assert d.observe(602, _snap(feeder_ch2=("empty", 303))) == []
    assert len(d.observe(603, _snap(feeder_ch2=("empty", 303)))) == 1


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("LOCAL_STATE_DB_PATH", str(tmp_path / "local_state.sqlite"))
    app = FastAPI()
    app.include_router(push.router)
    return TestClient(app)


def _subscribe(client: TestClient, name: str, events: dict) -> None:
    body = {"subscription": {"endpoint": f"https://push.example.net/{name}", "keys": {"p256dh": "p", "auth": "a"}}}
    assert client.post("/api/push/subscribe", json={**body, "events": events}).status_code == 200


def test_each_device_gets_what_it_asked_for_and_a_gone_one_is_dropped(client, monkeypatch) -> None:
    _subscribe(client, "all", {})
    _subscribe(client, "bins-off", {"bin_full": False})
    _subscribe(client, "gone", {})
    sent: list[str] = []

    def fake_send(subscription, message, key, *, ttl_s):
        sent.append(subscription["endpoint"].rsplit("/", 1)[1])
        return 410 if subscription["endpoint"].endswith("gone") else 201

    monkeypatch.setattr(webpush, "send", fake_send)
    store.notify("bin_full", {"title": "x"})
    assert sent == ["all", "gone"]
    assert [s["endpoint"].rsplit("/", 1)[1] for s in store.subscriptions()] == ["all", "bins-off"]

    sent.clear()
    store.notify("stopped", {"title": "x"}, unless="incident")
    assert sent == []


def test_the_key_stays_the_same(client) -> None:
    first = client.get("/api/push/public-key").json()["public_key"]
    assert client.get("/api/push/public-key").json()["public_key"] == first
    assert len(webpush.b64decode(first)) == 65


def test_a_plain_http_endpoint_is_refused(client) -> None:
    body = {"subscription": {"endpoint": "http://10.0.0.1/x", "keys": {"p256dh": "p", "auth": "a"}}}
    assert client.post("/api/push/subscribe", json=body).status_code == 400


def _dry_card():
    return {"kind": "hopper_dry", "title": "Hopper empty or blocked", "todo": "Fill it.", "subject": "C1", "since": 1}


def test_an_empty_hopper_is_told_and_then_the_backend_restarts() -> None:
    d = watcher.Detector()
    assert d.observe(0, _snap(incident=_dry_card(), restart_dry=True)) == []
    (notice,) = d.observe(9, _snap(incident=_dry_card(), restart_dry=True))
    assert notice.event == "incident" and notice.restart_after
    assert "restarts" in notice.body and "Fill it." in notice.body
    assert d.observe(20, _snap(incident=_dry_card(), restart_dry=True)) == []


def test_without_the_setting_or_for_another_incident_nothing_restarts() -> None:
    d = watcher.Detector()
    d.observe(0, _snap(incident=_dry_card()))
    (notice,) = d.observe(9, _snap(incident=_dry_card()))
    assert not notice.restart_after
    d = watcher.Detector()
    d.observe(0, _snap(incident=_card(), restart_dry=True))
    (notice,) = d.observe(9, _snap(incident=_card(), restart_dry=True))
    assert not notice.restart_after


def test_the_restart_follows_the_message(monkeypatch) -> None:
    order = []
    monkeypatch.setattr(watcher.store, "notify", lambda *a, **k: order.append("notify"))
    monkeypatch.setattr(watcher, "_restartBackend", lambda: order.append("restart"))
    monkeypatch.setattr(watcher, "readSnapshot", lambda: _snap(incident=_dry_card(), restart_dry=True))
    monkeypatch.setattr(watcher, "_machineName", lambda: "Sorter")
    w = watcher.PushWatcher()
    times = iter([0.0, 9.0])
    monkeypatch.setattr(watcher.time, "monotonic", lambda: next(times))
    w._tick()
    w._tick()
    assert order == ["notify", "restart"]
