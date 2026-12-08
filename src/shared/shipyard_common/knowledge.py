"""Knowledge lookups: contract clauses and hot-work rules (FR-18).

Azure AI Search index ``shipyard-knowledge`` online, ``data/knowledge/knowledge-documents.json`` locally.
Both return identical text, so evidence is the same in both modes (NFR-02).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from .config import Settings, credential, get_settings


class Knowledge(Protocol):
    def lookup(self, ref_ids: list[str]) -> dict[str, str]: ...

    def search(self, query: str, top: int = 5, doc_type: str | None = None) -> list[dict[str, Any]]: ...


def _format(doc: dict[str, Any]) -> str:
    return f"{doc['title']}: {doc['content']}"


class LocalKnowledge:
    def __init__(self, path: Path) -> None:
        self._docs: list[dict[str, Any]] = json.loads(Path(path).read_text(encoding="utf-8"))

    def lookup(self, ref_ids: list[str]) -> dict[str, str]:
        wanted = set(ref_ids)
        return {d["refId"]: _format(d) for d in self._docs if d["refId"] in wanted}

    def search(self, query: str, top: int = 5, doc_type: str | None = None) -> list[dict[str, Any]]:
        terms = [t for t in query.lower().split() if len(t) > 2]
        scored = []
        for doc in self._docs:
            if doc_type and doc["docType"] != doc_type:
                continue
            text = f"{doc['title']} {doc['content']} {doc['refId']}".lower()
            score = sum(text.count(t) for t in terms)
            if score:
                scored.append((-score, doc["refId"], doc))
        return [d for _, _, d in sorted(scored)[:top]]


class SearchKnowledge:
    def __init__(self, endpoint: str, index: str, agent: str | None = None) -> None:
        from azure.search.documents import SearchClient

        self._client = SearchClient(endpoint, index, credential(agent))

    def lookup(self, ref_ids: list[str]) -> dict[str, str]:
        if not ref_ids:
            return {}
        flt = "search.in(refId, '" + ",".join(sorted(set(ref_ids))) + "', ',')"
        results = self._client.search(search_text="*", filter=flt, top=len(set(ref_ids)))
        return {r["refId"]: _format(r) for r in results}

    def search(self, query: str, top: int = 5, doc_type: str | None = None) -> list[dict[str, Any]]:
        flt = f"docType eq '{doc_type}'" if doc_type else None
        return [dict(r) for r in self._client.search(search_text=query, filter=flt, top=top)]


def get_knowledge(agent: str | None = None, settings: Settings | None = None) -> Knowledge:
    settings = settings or get_settings()
    if settings.local_data or not settings.search_endpoint:
        return LocalKnowledge(settings.knowledge_dir / "knowledge-documents.json")
    return SearchKnowledge(settings.search_endpoint, settings.search_index, agent)
