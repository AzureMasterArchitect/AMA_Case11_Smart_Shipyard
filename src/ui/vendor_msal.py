"""Vendors MSAL.js (@azure/msal-browser) into src/ui/static/vendor (Specification/06-interfaces.md section 4.4).

The npm tarball is pinned by version and verified against its registry SHA-512 integrity before anything is
extracted. Only three files are written: the browser bundle, the MSAL v5 redirect bridge and the license.
The script needs only the Python standard library, so the UI image build runs it in a plain Python stage.

    python src/ui/vendor_msal.py                      # download, verify, extract
    python src/ui/vendor_msal.py --tarball msal.tgz   # offline: verify a local copy instead
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "5.27.0"
TARBALL_URL = f"https://registry.npmjs.org/@azure/msal-browser/-/msal-browser-{VERSION}.tgz"
INTEGRITY = "sha512-i2CKKyuCuOZEBZJiAoFK/viYZAP6CRaqqlkeHl3ViteDHOUE/tkI/Slq1cdGnwhkIB+k1OE0g00QGl9O0gAFNQ=="
# tarball member -> file name under static/vendor
FILES = {
    "package/lib/msal-browser.min.js": "msal-browser.min.js",
    "package/lib/redirect-bridge/msal-redirect-bridge.min.js": "msal-redirect-bridge.min.js",
    "package/LICENSE": "LICENSE.msal-browser.txt",
}
DEFAULT_DEST = Path(__file__).resolve().parent / "static" / "vendor"
MAX_TARBALL_BYTES = 50 * 1024 * 1024


class VendorError(Exception):
    """The tarball could not be downloaded, verified or unpacked."""


def verify_integrity(data: bytes, integrity: str = INTEGRITY) -> None:
    """Checks ``data`` against a Subresource Integrity string (``sha512-<base64>``)."""
    algorithm, _, expected = integrity.partition("-")
    if algorithm != "sha512" or not expected:
        raise VendorError(f"Unsupported integrity value: {integrity}")
    actual = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    if actual != expected:
        raise VendorError(f"Integrity check failed: expected sha512-{expected}, got sha512-{actual}")


def extract_files(data: bytes) -> dict[str, bytes]:
    """Returns ``{file name: content}`` for the files in ``FILES`` (nothing is written)."""
    result: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member_name, file_name in FILES.items():
            try:
                member = archive.getmember(member_name)
            except KeyError as exc:
                raise VendorError(f"{member_name} is missing from the tarball") from exc
            if not member.isfile():
                raise VendorError(f"{member_name} is not a regular file")
            handle = archive.extractfile(member)
            if handle is None:
                raise VendorError(f"{member_name} cannot be read")
            result[file_name] = handle.read()
    return result


def download(url: str = TARBALL_URL, timeout: float = 60.0) -> bytes:
    if not url.startswith("https://"):
        raise VendorError(f"Refusing to download over a non-HTTPS URL: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "shipyard-ui-vendor-msal"})  # noqa: S310 - https only
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https only
            data = response.read(MAX_TARBALL_BYTES + 1)
    except OSError as exc:
        raise VendorError(f"Download of {url} failed: {exc}") from exc
    if len(data) > MAX_TARBALL_BYTES:
        raise VendorError(f"{url} is larger than {MAX_TARBALL_BYTES} bytes")
    return data


def write_files(files: dict[str, bytes], dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in files.items():
        path = dest / name
        path.write_bytes(content)
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Vendor @azure/msal-browser {VERSION} into the UI static folder.")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="target folder (default: %(default)s)")
    parser.add_argument("--tarball", type=Path, help="use a local copy of the npm tarball instead of downloading")
    args = parser.parse_args(argv)
    try:
        data = args.tarball.read_bytes() if args.tarball else download()
        verify_integrity(data)
        written = write_files(extract_files(data), args.dest)
    except (VendorError, OSError) as exc:
        print(f"vendor_msal: {exc}", file=sys.stderr)
        return 1
    for path in written:
        print(f"vendor_msal: wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
