"""Whether a typed App private key is one that loads quickly, told without loading it.

Loading an RSA key tests its primes with the interpreter's lock held, for seconds when they are
large, so one member's paste would stop every request. The text's length alone does not bound it:
3,300 characters hold a 9,400-bit modulus beside a short exponent. So the numbers' sizes are read
from the DER. Every text is, however short: 510 characters hold a small modulus beside a 2,400-bit
prime.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Final

__all__ = ["MAX_KEY_CHARS", "private_key_problem"]

#: A 4096-bit key, the largest GitHub's own size leaves room for, is 3,272 characters as PKCS#8.
MAX_KEY_CHARS: Final = 3400
_MAX_BITS: Final = 4096
#: p, q, and what is taken modulo them: RSAPrivateKey's numbers from the fifth.
_MAX_PRIME_BITS: Final = 2048
_NUMBERS: Final = 9
_PEM: Final = re.compile(
    r"-----BEGIN (RSA )?PRIVATE KEY-----([A-Za-z0-9+/=\s]+)-----END (RSA )?PRIVATE KEY-----"
)
_RSA: Final = bytes.fromhex("06092a864886f70d0101010500")
_INTEGER, _OCTETS, _SEQUENCE = 2, 4, 0x30

_UNUSABLE: Final = "Enter the GitHub App's private key as GitHub gave it: one RSA private key"


class _NotDer(Exception):
    pass


def _read(data: bytes, tag: int) -> tuple[bytes, bytes]:
    """The body of the element `data` starts with, and what follows it."""
    if len(data) < 2 or data[0] != tag:
        raise _NotDer
    size, start = data[1], 2
    if size & 0x80:
        start += size & 0x7F
        if not 2 < start <= 4 or len(data) < start:
            raise _NotDer
        size = int.from_bytes(data[2:start], "big")
    if len(data) < start + size:
        raise _NotDer
    return data[start : start + size], data[start + size :]


def _whole(data: bytes, tag: int) -> bytes:
    body, rest = _read(data, tag)
    if rest:
        raise _NotDer
    return body


def _bits(der: bytes, *, pkcs8: bool) -> list[int]:
    """The size of each number of an RSAPrivateKey."""
    if pkcs8:
        version, rest = _read(_whole(der, _SEQUENCE), _INTEGER)
        algorithm, rest = _read(rest, _SEQUENCE)
        if version != b"\0" or algorithm != _RSA:
            raise _NotDer
        der = _whole(rest, _OCTETS)
    rest, sizes = _whole(der, _SEQUENCE), list[int]()
    while rest:
        number, rest = _read(rest, _INTEGER)
        sizes.append(int.from_bytes(number, "big").bit_length())
    return sizes


def private_key_problem(text: str) -> str | None:
    """What to tell the person, in words that repeat none of the key; None to go on."""
    pem = text.strip()
    if len(pem) > MAX_KEY_CHARS or pem.count("-----BEGIN") > 1:
        return f"{_UNUSABLE}, at most 4096 bits."
    found = _PEM.fullmatch(pem)
    if found is None or found[1] != found[3]:
        return f"{_UNUSABLE}."
    try:
        der = base64.b64decode("".join(found[2].split()), validate=True)
        sizes = _bits(der, pkcs8=found[1] is None)
    except (binascii.Error, _NotDer):
        return f"{_UNUSABLE}."
    if (
        len(sizes) != _NUMBERS
        or max(sizes) > _MAX_BITS
        or max(sizes[4:]) > _MAX_PRIME_BITS
    ):
        return f"{_UNUSABLE}, at most 4096 bits."
    return None
