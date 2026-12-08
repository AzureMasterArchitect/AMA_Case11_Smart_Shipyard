"""MSAL.js vendoring for the SPA (Specification/06-interfaces.md section 4.4); offline, nothing is written."""

from __future__ import annotations

import base64
import hashlib
import io
import tarfile
from pathlib import Path

import pytest
import vendor_msal
from vendor_msal import FILES, VendorError, extract_files, verify_integrity

UI_DIR = Path(vendor_msal.__file__).resolve().parent


def tarball(members: dict[str, bytes | None]) -> bytes:
    """A gzipped npm-like tarball; ``None`` adds a directory entry instead of a file."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def integrity_of(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


PACKAGE = {member: f"content of {member}".encode() for member in FILES} | {"package/package.json": b"{}"}


def test_tarball_is_pinned_to_an_exact_version_with_sha512_integrity() -> None:
    """Covers: CON-05, SEC-08 (VAL-C01)."""
    assert vendor_msal.TARBALL_URL == (
        f"https://registry.npmjs.org/@azure/msal-browser/-/msal-browser-{vendor_msal.VERSION}.tgz"
    )
    assert vendor_msal.VERSION.count(".") == 2
    assert all(part.isdigit() for part in vendor_msal.VERSION.split("."))
    assert vendor_msal.INTEGRITY.startswith("sha512-")
    assert len(base64.b64decode(vendor_msal.INTEGRITY.removeprefix("sha512-"))) == 64


def test_matching_integrity_passes_and_the_three_files_are_extracted() -> None:
    """Covers: SEC-08 (VAL-C01)."""
    data = tarball(PACKAGE)

    verify_integrity(data, integrity_of(data))
    files = extract_files(data)

    assert files == {name: f"content of {member}".encode() for member, name in FILES.items()}


@pytest.mark.parametrize(
    "integrity",
    ["sha512-" + base64.b64encode(b"x" * 64).decode(), "sha1-abc", "sha512-", "garbage"],
    ids=["mismatch", "weak-algorithm", "empty-digest", "no-algorithm"],
)
def test_wrong_or_unsupported_integrity_is_refused(integrity: str) -> None:
    """Covers: SEC-08 (VAL-C01)."""
    with pytest.raises(VendorError):
        verify_integrity(tarball(PACKAGE), integrity)


def test_the_pinned_integrity_rejects_a_tampered_tarball() -> None:
    """Covers: SEC-08 (VAL-C01)."""
    with pytest.raises(VendorError, match="Integrity check failed"):
        verify_integrity(tarball(PACKAGE))


@pytest.mark.parametrize("member", list(FILES))
def test_missing_or_non_regular_members_are_refused(member: str) -> None:
    """Covers: SEC-08 (VAL-C01)."""
    with pytest.raises(VendorError, match="missing"):
        extract_files(tarball({name: content for name, content in PACKAGE.items() if name != member}))
    with pytest.raises(VendorError, match="not a regular file"):
        extract_files(tarball(PACKAGE | {member: None}))


def test_downloads_only_over_https() -> None:
    """Covers: SEC-08 (VAL-C01)."""
    with pytest.raises(VendorError, match="non-HTTPS"):
        vendor_msal.download("http://registry.npmjs.org/msal.tgz")


def test_unreadable_local_tarball_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers: NFR-07 (VAL-I01)."""
    missing = UI_DIR / "does-not-exist" / "msal.tgz"

    assert vendor_msal.main(["--tarball", str(missing), "--dest", str(UI_DIR / "does-not-exist")]) == 1
    assert "vendor_msal:" in capsys.readouterr().err
    assert not (UI_DIR / "does-not-exist").exists()


def test_vendored_file_names_match_the_spa_and_the_image_build() -> None:
    """Covers: SEC-01, NFR-09 (VAL-C01)."""
    auth_js = (UI_DIR / "static" / "js" / "auth.js").read_text()
    dockerfile = (UI_DIR / "Dockerfile").read_text()

    assert vendor_msal.DEFAULT_DEST == UI_DIR / "static" / "vendor"
    for name in ("msal-browser.min.js", "msal-redirect-bridge.min.js"):
        assert name in FILES.values()
        assert f'"/vendor/{name}"' in auth_js
    assert "LICENSE.msal-browser.txt" in FILES.values()
    assert "vendor_msal.py --dest /build/vendor" in dockerfile
    assert "COPY --from=msal /build/vendor /app/src/ui/static/vendor" in dockerfile
