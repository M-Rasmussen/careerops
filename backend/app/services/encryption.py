"""Authenticated encryption at rest for Gmail credentials (and, later, retained Gmail data): AES-256-GCM with a key
derived from GMAIL_ENCRYPTION_KEY by HKDF-SHA256, one key per purpose, so each kind of data has its own key. Every
sealed value is bound to a context string (e.g. its file name), so it can't be moved to another place and still
open. Format: b"CO1" + 12-byte random nonce + ciphertext and tag. Losing the key makes sealed data unreadable."""
import base64
import binascii
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = b"CO1"
NONCE = 12


class Unreadable(Exception):
    """Sealed data that doesn't open with this key and context (another key, damaged or moved)."""


def parse_key(text: str) -> bytes:
    """32 bytes from base64 (standard or URL-safe; padding optional). Raises ValueError (the message names no value)."""
    t = text.strip().replace("+", "-").replace("/", "_").rstrip("=")
    try:
        raw = base64.b64decode(t + "=" * (-len(t) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != 32:
        raise ValueError("GMAIL_ENCRYPTION_KEY must be 32 random bytes, base64-encoded.")
    return raw


def _derive(key: bytes, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose.encode()).derive(key)


def keyed_hash(key: bytes, purpose: str, value: str) -> str:
    """HMAC-SHA256 under a purpose-derived key (hex, 128 bits): equality lookups without storing the value."""
    return hmac.new(_derive(key, purpose), value.encode(), hashlib.sha256).hexdigest()[:32]


class Sealer:
    def __init__(self, key: bytes, purpose: str) -> None:
        self._aead = AESGCM(_derive(key, purpose))

    def seal(self, plaintext: bytes, context: str) -> bytes:
        nonce = os.urandom(NONCE)
        return PREFIX + nonce + self._aead.encrypt(nonce, plaintext, context.encode())

    def open(self, sealed: bytes, context: str) -> bytes:
        head = len(PREFIX) + NONCE
        if not sealed.startswith(PREFIX) or len(sealed) < head + 16:
            raise Unreadable()
        try:
            return self._aead.decrypt(sealed[len(PREFIX):head], sealed[head:], context.encode())
        except InvalidTag:
            raise Unreadable() from None
