"""TBox extraction for the ontology feature.

`extract_tbox` reads the schema side of an RDF graph: classes, the class
hierarchy, properties (object / data / annotation) with their domain, range and
characteristics, and the OWL restrictions attached to classes as
``rdfs:subClassOf`` blank nodes.

Individuals (ABox) are deliberately ignored. The ontology tab is independent of
the knowledge-graph tab: it neither reads nor writes
``chunk_entity_relation_graph``, and nothing in the retrieval pipeline consumes
its output.
"""

from __future__ import annotations

from typing import Any

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS

SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
XSD = Namespace("http://www.w3.org/2001/XMLSchema#")

_RESERVED = (str(RDF), str(RDFS), str(OWL), str(XSD))

# (OWL restriction predicate, kind, how the value should be read)
_RESTRICTION_KINDS = (
    (OWL.someValuesFrom, "some", "class"),
    (OWL.allValuesFrom, "all", "class"),
    (OWL.hasValue, "hasValue", "literal"),
    (OWL.minCardinality, "minCardinality", "int"),
    (OWL.maxCardinality, "maxCardinality", "int"),
    (OWL.cardinality, "cardinality", "int"),
    (OWL.minQualifiedCardinality, "minCardinality", "int"),
    (OWL.maxQualifiedCardinality, "maxCardinality", "int"),
    (OWL.qualifiedCardinality, "cardinality", "int"),
)

_PROPERTY_KINDS = (
    (OWL.ObjectProperty, "object"),
    (OWL.DatatypeProperty, "data"),
    (OWL.AnnotationProperty, "annotation"),
)

_CHARACTERISTICS = (
    (OWL.FunctionalProperty, "functional"),
    (OWL.InverseFunctionalProperty, "inverseFunctional"),
    (OWL.TransitiveProperty, "transitive"),
    (OWL.SymmetricProperty, "symmetric"),
    (OWL.AsymmetricProperty, "asymmetric"),
    (OWL.ReflexiveProperty, "reflexive"),
    (OWL.IrreflexiveProperty, "irreflexive"),
)


def _is_reserved(iri: str) -> bool:
    return iri.startswith(_RESERVED)


def _local_name(iri: str) -> str:
    for separator in ("#", "/"):
        if separator in iri:
            tail = iri.rsplit(separator, 1)[-1]
            if tail:
                return tail
    return iri


def _expand(graph: Graph, node: Any, depth: int = 0) -> list[str]:
    """Flatten a named class or an ``owl:unionOf`` list to class IRIs."""
    if isinstance(node, URIRef):
        return [str(node)]
    if not isinstance(node, BNode) or depth > 8:
        return []
    union = graph.value(node, OWL.unionOf)
    if union is None:
        return []
    out: list[str] = []
    current = union
    seen: set[Any] = set()
    while current is not None and current not in seen and len(out) < 500:
        seen.add(current)
        head = graph.value(current, RDF.first)
        if head is None:
            break
        out.extend(_expand(graph, head, depth + 1))
        current = graph.value(current, RDF.rest)
    return out


def _labels(graph: Graph, subject: Any) -> dict[str, str]:
    labels: dict[str, str] = {}
    for predicate in (RDFS.label, SKOS.prefLabel):
        for obj in graph.objects(subject, predicate):
            if isinstance(obj, Literal):
                labels.setdefault(obj.language or "und", str(obj))
    return labels


def _pick_label(labels: dict[str, str], iri: str) -> str:
    for language in ("zh", "zh-cn", "zh-hans", "en", "und"):
        for key, value in labels.items():
            if key.lower() == language:
                return value
    if labels:
        return next(iter(labels.values()))
    return _local_name(iri)


def _comment(graph: Graph, subject: Any) -> str | None:
    for predicate in (RDFS.comment, SKOS.definition):
        for obj in graph.objects(subject, predicate):
            if isinstance(obj, Literal):
                return str(obj)
    return None


def _named(graph: Graph, subject: Any, predicate: Any) -> list[str]:
    out = []
    for obj in graph.objects(subject, predicate):
        if isinstance(obj, URIRef):
            out.append(str(obj))
    return sorted(set(out))


def _deprecated(graph: Graph, subject: Any) -> bool:
    for obj in graph.objects(subject, OWL.deprecated):
        if isinstance(obj, Literal) and str(obj).strip().lower() in {"true", "1"}:
            return True
    return False


def _collect_class_iris(graph: Graph) -> set[URIRef]:
    iris: set[URIRef] = set()
    for class_type in (OWL.Class, RDFS.Class):
        for subject in graph.subjects(RDF.type, class_type):
            if isinstance(subject, URIRef):
                iris.add(subject)
    # Some exports omit the declaration; the hierarchy and an object property's
    # domain/range still name the classes. Datatype ranges are excluded by the
    # reserved-namespace check, so XSD types cannot leak in as classes.
    for obj in graph.objects(None, RDFS.subClassOf):
        for candidate in _expand(graph, obj):
            if not _is_reserved(candidate):
                iris.add(URIRef(candidate))
    for obj in graph.objects(None, OWL.equivalentClass):
        for candidate in _expand(graph, obj):
            if not _is_reserved(candidate):
                iris.add(URIRef(candidate))
    for prop in graph.subjects(RDF.type, OWL.ObjectProperty):
        for predicate in (RDFS.domain, RDFS.range):
            for obj in graph.objects(prop, predicate):
                for candidate in _expand(graph, obj):
                    if not _is_reserved(candidate):
                        iris.add(URIRef(candidate))
    return iris


def _property_kind(graph: Graph, prop: URIRef) -> str | None:
    for rdf_type, kind in _PROPERTY_KINDS:
        if (prop, RDF.type, rdf_type) in graph:
            return kind
    if (prop, RDF.type, RDF.Property) in graph:
        ranges = [
            obj
            for obj in graph.objects(prop, RDFS.range)
            if isinstance(obj, URIRef)
        ]
        if ranges and all(
            str(obj).startswith(str(XSD)) or str(obj) == str(RDFS.Literal)
            for obj in ranges
        ):
            return "data"
        return "object"
    return None


def _restrictions(graph: Graph, class_iri: URIRef) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for node in graph.objects(class_iri, RDFS.subClassOf):
        if not isinstance(node, BNode):
            continue
        if (node, RDF.type, OWL.Restriction) not in graph:
            continue
        prop = graph.value(node, OWL.onProperty)
        prop_iri = str(prop) if isinstance(prop, URIRef) else None
        on_class = graph.value(node, OWL.onClass) or graph.value(
            node, OWL.onDataRange
        )
        on_class_iri = str(on_class) if isinstance(on_class, URIRef) else None
        for predicate, kind, value_kind in _RESTRICTION_KINDS:
            for obj in graph.objects(node, predicate):
                if value_kind == "int":
                    try:
                        value: Any = int(obj)
                    except (TypeError, ValueError):
                        value = None
                elif value_kind == "class":
                    expanded = _expand(graph, obj)
                    value = expanded[0] if expanded else None
                else:
                    value = str(obj)
                found.append(
                    {
                        "class": str(class_iri),
                        "property": prop_iri,
                        "kind": kind,
                        "value": value,
                        "on_class": on_class_iri,
                    }
                )
    return found


def extract_tbox(graph: Graph) -> dict[str, Any]:
    """Read classes, properties, restrictions and ontology-level metadata."""
    class_iris = _collect_class_iris(graph)
    classes: list[dict[str, Any]] = []
    constraints: list[dict[str, Any]] = []

    for iri in sorted(class_iris, key=str):
        iri_str = str(iri)
        labels = _labels(graph, iri)
        parents: list[str] = []
        for obj in graph.objects(iri, RDFS.subClassOf):
            parents.extend(_expand(graph, obj))
        classes.append(
            {
                "iri": iri_str,
                "label": _pick_label(labels, iri_str),
                "labels": labels,
                "comment": _comment(graph, iri),
                "parents": sorted(set(parents)),
                "equivalent": _named(graph, iri, OWL.equivalentClass),
                "disjoint_with": _named(graph, iri, OWL.disjointWith),
                "deprecated": _deprecated(graph, iri),
            }
        )
        constraints.extend(_restrictions(graph, iri))

    prop_iris: set[URIRef] = set()
    for rdf_type, _ in _PROPERTY_KINDS:
        for subject in graph.subjects(RDF.type, rdf_type):
            if isinstance(subject, URIRef):
                prop_iris.add(subject)
    for subject in graph.subjects(RDF.type, RDF.Property):
        if isinstance(subject, URIRef):
            prop_iris.add(subject)

    properties: list[dict[str, Any]] = []
    for iri in sorted(prop_iris, key=str):
        iri_str = str(iri)
        if _is_reserved(iri_str):
            continue
        kind = _property_kind(graph, iri)
        if kind is None:
            continue
        labels = _labels(graph, iri)
        domains: list[str] = []
        for obj in graph.objects(iri, RDFS.domain):
            domains.extend(_expand(graph, obj))
        ranges: list[str] = []
        for obj in graph.objects(iri, RDFS.range):
            ranges.extend(_expand(graph, obj))
        inverse = graph.value(iri, OWL.inverseOf)
        properties.append(
            {
                "iri": iri_str,
                "kind": kind,
                "label": _pick_label(labels, iri_str),
                "labels": labels,
                "comment": _comment(graph, iri),
                "domain": sorted(set(domains)),
                "range": sorted(set(ranges)),
                "sub_property_of": _named(graph, iri, RDFS.subPropertyOf),
                "inverse_of": str(inverse) if isinstance(inverse, URIRef) else None,
                "equivalent_property": _named(graph, iri, OWL.equivalentProperty),
                "characteristics": sorted(
                    name
                    for rdf_type, name in _CHARACTERISTICS
                    if (iri, RDF.type, rdf_type) in graph
                ),
                "deprecated": _deprecated(graph, iri),
            }
        )

    ontology_iris = sorted(
        str(subject)
        for subject in graph.subjects(RDF.type, OWL.Ontology)
        if isinstance(subject, URIRef)
    )
    imports: set[str] = set()
    for ontology_iri in ontology_iris:
        for obj in graph.objects(URIRef(ontology_iri), OWL.imports):
            imports.add(str(obj))

    object_properties = sum(1 for p in properties if p["kind"] == "object")
    data_properties = sum(1 for p in properties if p["kind"] == "data")
    annotation_properties = sum(1 for p in properties if p["kind"] == "annotation")
    return {
        "ontology_iris": ontology_iris,
        "imports": sorted(imports),
        "classes": classes,
        "properties": properties,
        "constraints": constraints,
        "stats": {
            "classes": len(classes),
            "object_properties": object_properties,
            "data_properties": data_properties,
            "annotation_properties": annotation_properties,
            "properties": len(properties),
            "constraints": len(constraints),
            "triples": len(graph),
        },
    }
