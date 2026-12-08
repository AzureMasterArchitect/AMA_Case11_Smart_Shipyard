"""Enclave documents passed from the postdeploy hook to the enclave seeding job (Specification/08 §3.11, §10.2).

``data/enclave`` must never be part of an image or a build context (SEC-05). The hook therefore reads the files on
the deployer's machine and hands them to one execution of the enclave job as the environment variable
``SEED_ENCLAVE_DOCUMENTS``: base64 of gzip-compressed JSON. The job decodes them and uploads them with its own
identity. Only the standard library is used, so the hook and the job share this module.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

ENVIRONMENT_VARIABLE = "SEED_ENCLAVE_DOCUMENTS"
FORMAT_VERSION = 1
# One environment variable must stay below Linux's 128 KiB limit for a single string.
MAX_ENCODED_LENGTH = 96 * 1024
SEED_CONTAINERS = frozenset({"change-orders", "design-extracts", "reference"})
_BLOB_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class DocumentError(ValueError):
    """The payload is malformed, too large or names a container or blob that the seed must not write."""


@dataclass(frozen=True)
class Document:
    container: str
    blob: str
    content_type: str
    data: bytes


def _checked(document: Document) -> Document:
    if document.container not in SEED_CONTAINERS:
        raise DocumentError(f"container {document.container!r} is not one of {sorted(SEED_CONTAINERS)}")
    segments = document.blob.split("/")
    if not all(_BLOB_SEGMENT.fullmatch(segment) and segment not in {".", ".."} for segment in segments):
        raise DocumentError(f"blob name {document.blob!r} is not a relative path of plain segments")
    return document


def encode_documents(documents: Iterable[Document]) -> str:
    """The value of ``SEED_ENCLAVE_DOCUMENTS`` (deterministic for the same documents)."""
    items = [
        {
            "container": document.container,
            "blob": document.blob,
            "contentType": document.content_type,
            "data": base64.b64encode(document.data).decode("ascii"),
        }
        for document in map(_checked, documents)
    ]
    if not items:
        raise DocumentError("no enclave documents to seed")
    raw = json.dumps({"version": FORMAT_VERSION, "documents": items}, separators=(",", ":"), sort_keys=True)
    encoded = base64.b64encode(gzip.compress(raw.encode("utf-8"), mtime=0)).decode("ascii")
    if len(encoded) > MAX_ENCODED_LENGTH:
        raise DocumentError(
            f"the encoded enclave documents need {len(encoded)} characters, more than {MAX_ENCODED_LENGTH}; "
            "keep data/enclave small (synthetic demo documents)"
        )
    return encoded


def decode_documents(value: str) -> list[Document]:
    """The documents of a ``SEED_ENCLAVE_DOCUMENTS`` value; every name is validated before anything is uploaded."""
    try:
        payload = json.loads(gzip.decompress(base64.b64decode(value, validate=True)))
    except (binascii.Error, OSError, EOFError, ValueError) as error:
        raise DocumentError(f"{ENVIRONMENT_VARIABLE} is not base64 of gzip-compressed JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("version") != FORMAT_VERSION:
        raise DocumentError(f"{ENVIRONMENT_VARIABLE} has an unknown format version")
    documents: list[Document] = []
    for item in payload.get("documents") or []:
        try:
            document = Document(
                str(item["container"]),
                str(item["blob"]),
                str(item["contentType"]),
                base64.b64decode(item["data"], validate=True),
            )
        except (KeyError, TypeError, binascii.Error) as error:
            raise DocumentError(f"{ENVIRONMENT_VARIABLE} contains a malformed document ({error})") from error
        documents.append(_checked(document))
    if not documents:
        raise DocumentError(f"{ENVIRONMENT_VARIABLE} contains no documents")
    return documents
