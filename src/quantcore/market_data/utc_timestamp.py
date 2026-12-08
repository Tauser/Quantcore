"""Offline verification of RFC 3161 timestamp responses against explicit trust roots."""

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

_SHA256_OID = bytes.fromhex("608648016503040201")
_SIGNED_DATA_OID = bytes.fromhex("2a864886f70d010702")
_TST_INFO_OID = bytes.fromhex("2a864886f70d0109100104")
_MAX_DER_SIZE = 256 * 1024
_MAX_TRUST_SIZE = 1024 * 1024


class TimestampVerificationError(ValueError):
    """The timestamp response could not be verified under the supplied trust policy."""


@dataclass(frozen=True)
class VerifiedRFC3161Timestamp:
    imprint_sha256: str
    response_sha256: str
    nonce: int
    policy_oid: str
    generated_at: datetime
    accuracy_us: int


def timestamp_query(imprint_sha256: str, nonce: int, policy_oid: str) -> bytes:
    """Build the DER TimeStampReq, requesting the signer certificate in the response."""
    if not re.fullmatch(r"[0-9a-f]{64}", imprint_sha256):
        raise ValueError("expected a lowercase SHA-256 imprint")
    if isinstance(nonce, bool) or not isinstance(nonce, int) or not 0 < nonce < 2**160:
        raise ValueError("expected a positive nonce of at most 160 bits")
    if len(policy_oid) > 160 or not re.fullmatch(r"[0-2](?:\.(?:0|[1-9][0-9]*))+", policy_oid):
        raise ValueError("expected a numerical timestamp policy OID")
    first, second, *arcs = map(int, policy_oid.split("."))
    if first < 2 and second >= 40:
        raise ValueError("invalid second arc of timestamp policy OID")
    oid = bytearray()
    for arc in (first * 40 + second, *arcs):
        encoded = [arc & 0x7F]
        while arc >= 128:
            arc >>= 7
            encoded.append((arc & 0x7F) | 0x80)
        oid.extend(reversed(encoded))

    digest_algorithm = _der(0x30, _der(0x06, _SHA256_OID) + b"\x05\x00")
    imprint = _der(0x30, digest_algorithm + _der(0x04, bytes.fromhex(imprint_sha256)))
    nonce_der = nonce.to_bytes((nonce.bit_length() + 8) // 8)
    return _der(
        0x30, b"\x02\x01\x01" + imprint + _der(0x06, oid) + _der(0x02, nonce_der) + b"\x01\x01\xff"
    )


@dataclass(frozen=True)
class RFC3161TimestampVerifier:
    """Use a configured OpenSSL 3 executable and local PEM trust roots.

    The certificate chain is evaluated at the signed generation time. Authority
    qualification and certificate revocation evidence are outside this check.
    """

    openssl: Path
    trusted_ca_pem: bytes

    def __post_init__(self) -> None:
        if not self.openssl.is_absolute() or not self.openssl.is_file():
            raise ValueError("expected an absolute path to the OpenSSL executable")
        if (
            not isinstance(self.trusted_ca_pem, bytes)
            or not 0 < len(self.trusted_ca_pem) <= _MAX_TRUST_SIZE
        ):
            raise ValueError("expected a bounded PEM trust bundle")

    def verify(
        self, response_der: bytes, *, imprint_sha256: str, nonce: int, policy_oid: str
    ) -> VerifiedRFC3161Timestamp:
        query_der = timestamp_query(imprint_sha256, nonce, policy_oid)
        if not isinstance(response_der, bytes) or not 0 < len(response_der) <= _MAX_DER_SIZE:
            raise TimestampVerificationError("timestamp response has an invalid size")
        generated_at, accuracy_us = _signed_time(response_der)
        epoch = (generated_at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(seconds=1)
        try:
            with TemporaryDirectory(prefix="quantcore-rfc3161-") as directory:
                work = Path(directory)
                (work / "response.der").write_bytes(response_der)
                (work / "query.der").write_bytes(query_der)
                (work / "roots.pem").write_bytes(self.trusted_ca_pem)
                config = work / "openssl.cnf"
                config.touch()
                environment = {**os.environ, "OPENSSL_CONF": str(config)}
                subprocess.run(
                    [
                        str(self.openssl),
                        "ts",
                        "-verify",
                        "-in",
                        "response.der",
                        "-queryfile",
                        "query.der",
                        "-CAfile",
                        "roots.pem",
                        "-attime",
                        str(epoch),
                        "-auth_level",
                        "2",
                        "-x509_strict",
                    ],
                    cwd=work,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=10,
                )
        except OSError, subprocess.SubprocessError:
            raise TimestampVerificationError("OpenSSL timestamp verification failed") from None
        return VerifiedRFC3161Timestamp(
            imprint_sha256,
            sha256(response_der).hexdigest(),
            nonce,
            policy_oid,
            generated_at,
            accuracy_us,
        )


def _der(tag: int, value: bytes | bytearray) -> bytes:
    length = len(value)
    if length < 128:
        return bytes((tag, length)) + value
    width = (length.bit_length() + 7) // 8
    return bytes((tag, 0x80 | width)) + length.to_bytes(width) + value


class _DERReader:
    """Read just the DER fields needed to reach and decode the signed time."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    def peek(self) -> int | None:
        return self.data[self.offset] if self.offset < len(self.data) else None

    def take(self, tag: int) -> bytes:
        start = self.offset + 2
        if self.peek() != tag or start > len(self.data):
            raise TimestampVerificationError("unexpected timestamp DER field")
        length = self.data[start - 1]
        if length >= 128:
            width = length & 0x7F
            raw_length = self.data[start : start + width]
            if not 1 <= width <= 3 or len(raw_length) != width or raw_length[0] == 0:
                raise TimestampVerificationError("invalid timestamp DER length")
            length = int.from_bytes(raw_length)
            if length < 128:
                raise TimestampVerificationError("invalid timestamp DER length")
            start += width
        end = start + length
        if end > len(self.data):
            raise TimestampVerificationError("truncated timestamp DER field")
        self.offset = end
        return self.data[start:end]

    def single(self, tag: int) -> bytes:
        value = self.take(tag)
        if self.peek() is not None:
            raise TimestampVerificationError("unexpected trailing timestamp DER data")
        return value


def _signed_time(response_der: bytes) -> tuple[datetime, int]:
    response = _DERReader(_DERReader(response_der).single(0x30))
    response.take(0x30)  # PKIStatusInfo
    token = _DERReader(response.single(0x30))
    if token.take(0x06) != _SIGNED_DATA_OID:
        raise TimestampVerificationError("expected a SignedData timestamp token")
    signed_data = _DERReader(_DERReader(token.single(0xA0)).single(0x30))
    signed_data.take(0x02)  # version
    signed_data.take(0x31)  # digestAlgorithms
    content = _DERReader(signed_data.take(0x30))
    if content.take(0x06) != _TST_INFO_OID:
        raise TimestampVerificationError("expected encapsulated TSTInfo")
    info_der = _DERReader(content.single(0xA0)).single(0x04)
    info = _DERReader(_DERReader(info_der).single(0x30))
    info.take(0x02)  # version
    info.take(0x06)  # policy
    info.take(0x30)  # messageImprint
    info.take(0x02)  # serialNumber
    time = re.fullmatch(rb"([0-9]{14})(?:\.([0-9]{0,5}[1-9]))?Z", info.take(0x18))
    if time is None:
        raise TimestampVerificationError("expected canonical UTC genTime at microsecond resolution")
    if info.peek() != 0x30:
        raise TimestampVerificationError("timestamp lacks an explicit accuracy")
    accuracy = _DERReader(info.take(0x30))
    accuracy_us = 0
    for tag, factor in ((0x02, 1_000_000), (0x80, 1_000), (0x81, 1)):
        if accuracy.peek() == tag:
            raw = accuracy.take(tag)
            if not 1 <= len(raw) <= 8 or (len(raw) > 1 and raw[0] == 0 and raw[1] < 128):
                raise TimestampVerificationError("invalid DER timestamp accuracy")
            part = int.from_bytes(raw, signed=True)
            if part < 0 or (tag != 0x02 and not 1 <= part <= 999):
                raise TimestampVerificationError("invalid timestamp accuracy component")
            accuracy_us += part * factor
    if accuracy.peek() is not None or accuracy_us == 0:
        raise TimestampVerificationError("expected positive timestamp accuracy")
    try:
        generated_at = datetime.strptime(time[1].decode("ascii"), "%Y%m%d%H%M%S").replace(
            tzinfo=UTC, microsecond=int((time[2] or b"").ljust(6, b"0"))
        )
        delta = timedelta(microseconds=accuracy_us)
        _ = generated_at - delta, generated_at + delta
    except OverflowError, ValueError:
        raise TimestampVerificationError("timestamp bounds exceed the UTC datetime range") from None
    return generated_at, accuracy_us
