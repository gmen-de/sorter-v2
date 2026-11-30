"""The Web Push protocol: message encryption (RFC 8291, aes128gcm) and the
sender's signature (VAPID, RFC 8292).

The machine only sends outward, to the push service the browser named in its
subscription; that service delivers to the device.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Who a push service may contact about this sender (VAPID "sub"). Apple
# refuses a message without one.
CONTACT = "https://github.com/basicallysource/sorter-v2"

_RECORD_SIZE = 4096
_TOKEN_LIFETIME_S = 12 * 3600
_TIMEOUT_S = 10.0


def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def publicBytes(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def privateKeyFromText(text: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(b64decode(text), "big"), ec.SECP256R1())


def newPrivateKeyText() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return b64encode(key.private_numbers().private_value.to_bytes(32, "big"))


def _derive(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(
    plaintext: bytes,
    p256dh: str,
    auth: str,
    *,
    sender_key: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """The request body for one subscription. ``sender_key`` and ``salt`` are
    new for every message; a caller passes them only to check a known result."""
    receiver_public = b64decode(p256dh)
    receiver_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_public)
    sender_key = sender_key or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    sender_public = publicBytes(sender_key.public_key())

    shared = sender_key.exchange(ec.ECDH(), receiver_key)
    ikm = _derive(b64decode(auth), shared, b"WebPush: info\x00" + receiver_public + sender_public, 32)
    key = _derive(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _derive(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    # 0x02 marks the last (here: only) record.
    ciphertext = AESGCM(key).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack(">IB", _RECORD_SIZE, len(sender_public)) + sender_public
    return header + ciphertext


def vapidHeader(endpoint: str, private_key_text: str, *, now: float | None = None) -> str:
    key = privateKeyFromText(private_key_text)
    parsed = urlsplit(endpoint)
    claims = {
        "aud": f"{parsed.scheme}://{parsed.netloc}",
        "exp": int((time.time() if now is None else now) + _TOKEN_LIFETIME_S),
        "sub": CONTACT,
    }
    signing_input = ".".join(
        b64encode(json.dumps(part, separators=(",", ":")).encode())
        for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    r, s = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    token = f"{signing_input}.{b64encode(signature)}"
    return f"vapid t={token}, k={b64encode(publicBytes(key.public_key()))}"


def send(subscription: dict, message: dict, private_key_text: str, *, ttl_s: int) -> int:
    """Hand one message to the subscription's push service; returns its status."""
    response = requests.post(
        subscription["endpoint"],
        data=encrypt(json.dumps(message).encode(), subscription["p256dh"], subscription["auth"]),
        headers={
            "Authorization": vapidHeader(subscription["endpoint"], private_key_text),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(ttl_s),
            "Urgency": "high",
        },
        timeout=_TIMEOUT_S,
        allow_redirects=False,
    )
    return response.status_code
