import os
import shutil
import subprocess
from datetime import UTC
from hashlib import sha256
from pathlib import Path

import pytest

from quantcore.market_data.utc_timestamp import (
    RFC3161TimestampVerifier,
    TimestampVerificationError,
    timestamp_query,
)

pytestmark = pytest.mark.synthetic

_IMPRINT = sha256(b"synthetic UTC marker").hexdigest()
_NONCE = 2**159 + 47
_POLICY = "2.999.3161.1"


@pytest.fixture(scope="module")
def timestamp_fixture(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    executable = shutil.which("openssl")
    if executable is None and os.name == "nt":
        git_openssl = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / (
            "Git/ucrt64/bin/openssl.exe"
        )
        if git_openssl.is_file():
            executable = str(git_openssl)
    if executable is None:
        pytest.skip("OpenSSL 3 executable unavailable")
    openssl = Path(executable).resolve()
    work = tmp_path_factory.mktemp("synthetic-tsa")

    def run(*args: str) -> None:
        subprocess.run([str(openssl), *args], cwd=work, capture_output=True, check=True, timeout=10)

    root_options = (
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-noenc",
        "-days",
        "2",
        "-subj",
        "/CN=Synthetic test root",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    run(*root_options, "-keyout", "root.key", "-out", "root.pem")
    run(*root_options, "-keyout", "wrong.key", "-out", "wrong.pem")
    run(
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-noenc",
        "-subj",
        "/CN=Synthetic TSA",
        "-keyout",
        "tsa.key",
        "-out",
        "tsa.csr",
    )
    (work / "tsa.ext").write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=critical,timeStamping\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid\n",
        encoding="ascii",
    )
    run(
        "x509",
        "-req",
        "-in",
        "tsa.csr",
        "-CA",
        "root.pem",
        "-CAkey",
        "root.key",
        "-days",
        "1",
        "-extfile",
        "tsa.ext",
        "-out",
        "tsa.pem",
    )
    (work / "query.der").write_bytes(timestamp_query(_IMPRINT, _NONCE, _POLICY))
    (work / "serial").write_text("01\n", encoding="ascii")
    config = (
        "[tsa]\n"
        "default_tsa = section\n"
        "[section]\n"
        "serial = serial\n"
        "signer_cert = tsa.pem\n"
        "signer_key = tsa.key\n"
        "signer_digest = sha256\n"
        f"default_policy = {_POLICY}\n"
        "digests = sha256\n"
        "clock_precision_digits = 6\n"
        "ess_cert_id_chain = no\n"
        "ess_cert_id_alg = sha256\n"
    )
    for name, accuracy in (
        ("valid", "accuracy = secs:1, millisecs:995, microsecs:129\n"),
        ("no-accuracy", ""),
    ):
        (work / "tsa.conf").write_text(config + accuracy, encoding="ascii")
        run("ts", "-reply", "-config", "tsa.conf", "-queryfile", "query.der", "-out", f"{name}.der")
    return openssl, work


def test_verifies_synthetic_timestamp(timestamp_fixture: tuple[Path, Path]) -> None:
    openssl, work = timestamp_fixture
    verifier = RFC3161TimestampVerifier(openssl, (work / "root.pem").read_bytes())
    response = (work / "valid.der").read_bytes()
    stamp = verifier.verify(response, imprint_sha256=_IMPRINT, nonce=_NONCE, policy_oid=_POLICY)
    assert stamp.response_sha256 == sha256(response).hexdigest()
    assert stamp.imprint_sha256 == _IMPRINT
    assert stamp.policy_oid == _POLICY
    assert stamp.nonce == _NONCE
    assert stamp.generated_at.tzinfo is UTC
    assert stamp.accuracy_us == 1_995_129


@pytest.mark.parametrize(
    ("imprint", "nonce", "policy"),
    [("00" * 32, _NONCE, _POLICY), (_IMPRINT, _NONCE + 1, _POLICY), (_IMPRINT, _NONCE, "1.2.3")],
)
def test_rejects_response_for_different_request(
    timestamp_fixture: tuple[Path, Path], imprint: str, nonce: int, policy: str
) -> None:
    openssl, work = timestamp_fixture
    verifier = RFC3161TimestampVerifier(openssl, (work / "root.pem").read_bytes())
    with pytest.raises(TimestampVerificationError, match="OpenSSL"):
        verifier.verify(
            (work / "valid.der").read_bytes(),
            imprint_sha256=imprint,
            nonce=nonce,
            policy_oid=policy,
        )


@pytest.mark.parametrize("malformation", ["trust", "signature", "accuracy", "trailing", "size"])
def test_rejects_unverified_timestamps(
    timestamp_fixture: tuple[Path, Path], malformation: str
) -> None:
    openssl, work = timestamp_fixture
    trust = (work / ("wrong.pem" if malformation == "trust" else "root.pem")).read_bytes()
    verifier = RFC3161TimestampVerifier(openssl, trust)
    response = (work / "valid.der").read_bytes()
    match malformation:
        case "signature":
            response = response[:-1] + bytes([response[-1] ^ 1])
        case "accuracy":
            response = (work / "no-accuracy.der").read_bytes()
        case "trailing":
            response += b"\x00"
        case "size":
            response = b"\x00" * (256 * 1024 + 1)
    with pytest.raises(TimestampVerificationError):
        verifier.verify(response, imprint_sha256=_IMPRINT, nonce=_NONCE, policy_oid=_POLICY)


@pytest.mark.parametrize(
    ("nonce", "oid"), [(True, _POLICY), (0, _POLICY), (1, "1.40"), (1, "1.02")]
)
def test_rejects_invalid_query_parameters(nonce: int, oid: str) -> None:
    with pytest.raises(ValueError):
        timestamp_query(_IMPRINT, nonce, oid)
