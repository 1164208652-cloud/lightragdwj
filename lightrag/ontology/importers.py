"""Import (and export) standard RDF/OWL serializations for the ontology tab.

Supported inputs: Turtle (.ttl), RDF/XML (.rdf / .xml), OWL-as-RDF/XML (.owl),
JSON-LD (.jsonld) and N-Triples (.nt). OWL/XML (the functional-syntax XML
serialization) is NOT supported -- rdflib has no parser for it -- and SQLite is
not an ontology format; neither is claimed here.
"""

from __future__ import annotations

import os

from rdflib import Graph


class OntologyImportError(ValueError):
    """The uploaded bytes could not be parsed as an RDF graph."""


# filename suffix -> formats to try, in order
_SUFFIX_FORMATS: dict[str, list[str]] = {
    ".ttl": ["turtle"],
    ".turtle": ["turtle"],
    ".owl": ["xml", "turtle"],
    ".rdf": ["xml"],
    ".xml": ["xml"],
    ".jsonld": ["json-ld"],
    ".json": ["json-ld"],
    ".nt": ["nt"],
    ".n3": ["n3"],
}

#: Shown in the UI, so the accepted set is discoverable rather than guessed.
SUPPORTED_FORMATS: list[dict[str, str]] = [
    {"extension": ".ttl", "name": "Turtle"},
    {"extension": ".owl", "name": "OWL / RDF-XML"},
    {"extension": ".rdf", "name": "RDF/XML"},
    {"extension": ".jsonld", "name": "JSON-LD"},
    {"extension": ".nt", "name": "N-Triples"},
]


def candidate_formats(filename: str) -> list[str]:
    suffix = os.path.splitext(filename or "")[1].lower()
    formats = _SUFFIX_FORMATS.get(suffix)
    if formats:
        return list(formats)
    return ["turtle", "xml", "json-ld"]


def parse_ontology(data: bytes, filename: str = "") -> tuple[Graph, str]:
    """Parse ``data`` into an rdflib Graph, returning (graph, format used).

    The suffix is only a hint: a ``.owl`` file can be RDF/XML or Turtle in
    practice, so the candidates are tried in order and the first one that yields
    a non-empty graph wins.
    """
    if not data:
        raise OntologyImportError("the uploaded file is empty")
    errors: list[str] = []
    for rdf_format in candidate_formats(filename):
        graph = Graph()
        try:
            graph.parse(data=data, format=rdf_format)
        except Exception as exc:  # noqa: BLE001 - reported back to the caller
            errors.append(f"{rdf_format}: {type(exc).__name__}: {exc}")
            continue
        if len(graph) == 0:
            errors.append(f"{rdf_format}: parsed to an empty graph")
            continue
        return graph, rdf_format
    detail = "; ".join(errors) if errors else "no parser accepted the file"
    raise OntologyImportError(f"could not parse as RDF/OWL ({detail})")
