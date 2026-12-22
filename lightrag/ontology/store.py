"""File-backed store for the ontology tab.

Layout under ``<working_dir>/ontology``::

    <id>/ontology.ttl    canonical serialization (Turtle)
    <id>/model.json      the extracted TBox model (what the UI/API reads)
    <id>/meta.json       name, source filename, format, timestamp, stats

The store is deliberately separate from every LightRAG storage: it is not a KV,
vector, graph or doc-status backend, and nothing here participates in ingestion
or retrieval. Ontologies are independent objects in the same working directory,
which is what the ``ontology`` tab shows.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from typing import Any

from rdflib import Graph

from .importers import parse_ontology
from .model import extract_tbox
from .validate import validate_tbox

_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_EXPORT_FORMATS: dict[str, tuple[str, str, str]] = {
    "ttl": ("turtle", "text/turtle", "ttl"),
    "rdf": ("xml", "application/rdf+xml", "rdf"),
    "jsonld": ("json-ld", "application/ld+json", "jsonld"),
    "nt": ("nt", "application/n-triples", "nt"),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OntologyStore:
    def __init__(self, root_dir: str) -> None:
        self.root_dir = os.path.abspath(root_dir)
        os.makedirs(self.root_dir, exist_ok=True)

    # ---------------------------------------------------------------- paths

    def _dir(self, ontology_id: str) -> str:
        return os.path.join(self.root_dir, ontology_id)

    @staticmethod
    def _valid_id(ontology_id: str) -> bool:
        return bool(_ID_PATTERN.match(ontology_id or ""))

    @staticmethod
    def _atomic_write(path: str, payload: bytes) -> None:
        tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        with open(tmp, "wb") as handle:
            handle.write(payload)
        os.replace(tmp, path)

    def _next_id(self, name: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.")
        if not slug:
            slug = f"onto-{uuid.uuid4().hex[:8]}"
        slug = slug[:48]
        candidate = slug
        index = 2
        while os.path.exists(self._dir(candidate)):
            candidate = f"{slug}-{index}"
            index += 1
        return candidate

    # ---------------------------------------------------------------- reads

    def list(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for entry in os.listdir(self.root_dir):
            meta = self.get_meta(entry)
            if meta is not None:
                items.append(meta)
        items.sort(key=lambda item: (item.get("created_at") or "", item.get("id") or ""), reverse=True)
        return items

    def get_meta(self, ontology_id: str) -> dict[str, Any] | None:
        if not self._valid_id(ontology_id):
            return None
        path = os.path.join(self._dir(ontology_id), "meta.json")
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def get_model(self, ontology_id: str) -> dict[str, Any] | None:
        if not self._valid_id(ontology_id):
            return None
        path = os.path.join(self._dir(ontology_id), "model.json")
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def get_detail(self, ontology_id: str) -> dict[str, Any] | None:
        meta = self.get_meta(ontology_id)
        model = self.get_model(ontology_id)
        if meta is None or model is None:
            return None
        return {**meta, **model}

    def graph(self, ontology_id: str) -> Graph | None:
        """The stored TBox as an rdflib Graph (used by the SPARQL endpoint)."""
        if not self._valid_id(ontology_id):
            return None
        path = os.path.join(self._dir(ontology_id), "ontology.ttl")
        try:
            graph = Graph()
            graph.parse(path, format="turtle")
            return graph
        except (FileNotFoundError, OSError):
            return None

    # --------------------------------------------------------------- writes

    def create(self, name: str, data: bytes, filename: str) -> dict[str, Any]:
        graph, rdf_format = parse_ontology(data, filename)
        tbox = extract_tbox(graph)
        ontology_id = self._next_id(name or filename or "ontology")
        directory = self._dir(ontology_id)
        os.makedirs(directory, exist_ok=True)
        timestamp = _now()

        serialized = graph.serialize(format="turtle")
        payload = serialized.encode("utf-8") if isinstance(serialized, str) else serialized
        self._atomic_write(os.path.join(directory, "ontology.ttl"), payload)
        self._atomic_write(
            os.path.join(directory, "model.json"),
            json.dumps(tbox, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        meta = {
            "id": ontology_id,
            "name": name or filename or ontology_id,
            "source_filename": filename,
            "format": rdf_format,
            "created_at": timestamp,
            "updated_at": timestamp,
            "size_bytes": len(data),
            "stats": tbox.get("stats", {}),
            "ontology_iris": tbox.get("ontology_iris", []),
        }
        self._atomic_write(
            os.path.join(directory, "meta.json"),
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        return {**meta, **tbox}

    def delete(self, ontology_id: str) -> bool:
        if not self._valid_id(ontology_id):
            return False
        directory = self._dir(ontology_id)
        if not os.path.isdir(directory):
            return False
        shutil.rmtree(directory)
        return True

    def validate(self, ontology_id: str) -> dict[str, Any] | None:
        model = self.get_model(ontology_id)
        if model is None:
            return None
        return validate_tbox(model)

    def export(self, ontology_id: str, fmt: str = "ttl") -> tuple[bytes, str, str] | None:
        """Serialize the stored graph to ``fmt``, returning (bytes, media type, ext)."""
        if not self._valid_id(ontology_id):
            return None
        specification = _EXPORT_FORMATS.get(fmt)
        if specification is None:
            return None
        path = os.path.join(self._dir(ontology_id), "ontology.ttl")
        try:
            graph = Graph()
            graph.parse(path, format="turtle")
            serialized = graph.serialize(format=specification[0])
        except (FileNotFoundError, OSError, ValueError):
            return None
        payload = serialized.encode("utf-8") if isinstance(serialized, str) else serialized
        return payload, specification[1], specification[2]
