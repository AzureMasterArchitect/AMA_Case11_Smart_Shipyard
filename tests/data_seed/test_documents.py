"""``shipyard_seed.documents``: the enclave documents handed from the postdeploy hook to the enclave seeding job.

Covers: SEC-05, SEC-10, DATA-01 (VAL-S01, VAL-C01).
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import re

import pytest
from shipyard_seed import documents
from shipyard_seed.documents import Document, DocumentError

from tests.infra.support import MODULES_DIR

CHANGE_ORDER = Document("change-orders", "CO-1.json", "application/json", b'{"changeOrderId": "CO-1"}')
REFERENCE = Document("reference", "maps/work-type-map.json", "application/json", '{"Ü": 1}'.encode())


def _value(payload: object) -> str:
    return base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()


def test_documents_round_trip_deterministically() -> None:
    """Covers: DATA-01, SEC-05, DEP-04 (VAL-C01, VAL-C06)."""
    value = documents.encode_documents([CHANGE_ORDER, REFERENCE])

    assert documents.decode_documents(value) == [CHANGE_ORDER, REFERENCE]
    assert documents.encode_documents([CHANGE_ORDER, REFERENCE]) == value, "same documents, same value (gzip mtime 0)"
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", value), "a plain environment-variable value"
    assert documents.ENVIRONMENT_VARIABLE == "SEED_ENCLAVE_DOCUMENTS"


def test_seed_containers_are_the_read_only_enclave_containers() -> None:
    """Covers: SEC-05, DATA-01 (VAL-S01)."""
    text = (MODULES_DIR / "enclave" / "storage.bicep").read_text(encoding="utf-8")
    block = re.search(r"var containerNames = \[\n(?P<body>.*?)\n\]", text, re.DOTALL)
    assert block
    assert documents.SEED_CONTAINERS == set(re.findall(r"'([^']+)'", block.group("body")))
    assert "impact-summaries" not in documents.SEED_CONTAINERS, "only the design agent writes impact summaries"


@pytest.mark.parametrize(
    ("container", "blob"),
    [
        ("impact-summaries", "x.md"),
        ("$web", "index.html"),
        ("change-orders", "../reference/x.json"),
        ("change-orders", "a//b.json"),
        ("change-orders", "/abs.json"),
        ("change-orders", ".hidden"),
        ("change-orders", "a/./b.json"),
        ("change-orders", "x y.json"),
        ("change-orders", ""),
    ],
)
def test_names_outside_the_seed_layout_are_rejected(container: str, blob: str) -> None:
    """Covers: SEC-05 (VAL-S01)."""
    document = Document(container, blob, "application/json", b"{}")
    with pytest.raises(DocumentError):
        documents.encode_documents([document])
    item = {"container": container, "blob": blob, "contentType": "application/json", "data": ""}
    with pytest.raises(DocumentError):
        documents.decode_documents(_value({"version": 1, "documents": [item]}))


def test_malformed_or_oversized_values_are_rejected() -> None:
    """Covers: SEC-05, DATA-01 (VAL-S01, VAL-C01)."""
    item = {"container": "reference", "blob": "x.json", "contentType": "application/json", "data": "e30="}
    for value in (
        "not base64 !",
        base64.b64encode(b"not gzip").decode(),
        _value([item]),
        _value({"version": 2, "documents": [item]}),
        _value({"version": 1, "documents": []}),
        _value({"version": 1, "documents": [{"container": "reference"}]}),
        _value({"version": 1, "documents": [{**item, "data": "***"}]}),
    ):
        with pytest.raises(DocumentError):
            documents.decode_documents(value)

    with pytest.raises(DocumentError, match="no enclave documents"):
        documents.encode_documents([])
    noise = os.urandom(documents.MAX_ENCODED_LENGTH)
    with pytest.raises(DocumentError, match="keep data/enclave small"):
        documents.encode_documents([Document("design-extracts", "big.bin", "application/octet-stream", noise)])
