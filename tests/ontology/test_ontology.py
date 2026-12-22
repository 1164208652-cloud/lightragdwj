from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# lightrag.api.config calls initialize_config() at import time, which parses
# sys.argv -- so the router import has to happen with pytest's arguments hidden,
# exactly as test_ollama_query_mode.py does for the same reason.
_original_argv = sys.argv[:]
sys.argv = [sys.argv[0]]
try:
    from lightrag.api.routers.ontology_routes import create_ontology_routes
finally:
    sys.argv = _original_argv
from lightrag.ontology import (
    OntologyImportError,
    OntologyStore,
    extract_tbox,
    parse_ontology,
    validate_tbox,
)

pytestmark = pytest.mark.offline

SAMPLE = """@prefix : <http://example.com/onto#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

<http://example.com/onto> a owl:Ontology ; rdfs:label "Demo"@en .

:Company a owl:Class ; rdfs:label "公司"@zh, "Company"@en .
:Supplier a owl:Class ; rdfs:label "供应商"@zh ; rdfs:subClassOf :Company .
:supplies a owl:ObjectProperty ; rdfs:label "供应"@zh ;
    rdfs:domain :Supplier ; rdfs:range :Company ; a owl:TransitiveProperty .
:hasSite a owl:ObjectProperty ; rdfs:domain :Company ; rdfs:range :Supplier .
:siteCode a owl:DatatypeProperty ; rdfs:label "站点编号"@zh ;
    rdfs:domain :Company ; rdfs:range xsd:string .
:Company rdfs:subClassOf [ a owl:Restriction ; owl:onProperty :hasSite ;
    owl:minCardinality 1 ] .
:Supplier rdfs:subClassOf [ a owl:Restriction ; owl:onProperty :supplies ;
    owl:someValuesFrom :Company ] .
:Unlabeled a owl:Class .
"""

CYCLE = """@prefix : <http://example.com/cycle#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:A a owl:Class ; rdfs:subClassOf :B .
:B a owl:Class ; rdfs:subClassOf :A .
"""


def _model():
    graph, rdf_format = parse_ontology(SAMPLE.encode(), "sample.ttl")
    assert rdf_format == "turtle"
    return extract_tbox(graph)


def test_extract_tbox_reads_the_schema():
    model = _model()
    assert model["stats"]["classes"] == 3
    assert model["stats"]["object_properties"] == 2
    assert model["stats"]["data_properties"] == 1
    assert model["stats"]["constraints"] == 2
    assert model["ontology_iris"] == ["http://example.com/onto"]

    by_iri = {cls["iri"]: cls for cls in model["classes"]}
    company = by_iri["http://example.com/onto#Company"]
    supplier = by_iri["http://example.com/onto#Supplier"]
    # A zh label wins over the en one; a class with no label falls back to its
    # local name.
    assert company["label"] == "公司"
    assert supplier["parents"] == ["http://example.com/onto#Company"]
    assert by_iri["http://example.com/onto#Unlabeled"]["label"] == "Unlabeled"

    props = {prop["iri"].rsplit("#", 1)[-1]: prop for prop in model["properties"]}
    assert props["supplies"]["kind"] == "object"
    assert props["supplies"]["characteristics"] == ["transitive"]
    assert props["siteCode"]["kind"] == "data"
    assert props["siteCode"]["range"] == ["http://www.w3.org/2001/XMLSchema#string"]

    kinds = {constraint["kind"] for constraint in model["constraints"]}
    assert kinds == {"minCardinality", "some"}


def test_parse_rejects_non_rdf_input():
    with pytest.raises(OntologyImportError):
        parse_ontology(b"this is not turtle", "bad.ttl")
    with pytest.raises(OntologyImportError):
        parse_ontology(b"", "empty.ttl")


def test_validate_flags_missing_labels_and_cycles():
    report = validate_tbox(_model())
    assert report["ok"] is True
    assert any(issue["code"] == "missing_label" for issue in report["issues"])

    cycle_model = extract_tbox(parse_ontology(CYCLE.encode(), "cycle.ttl")[0])
    cycle_report = validate_tbox(cycle_model)
    assert cycle_report["ok"] is False
    assert any(issue["code"] == "subclass_cycle" for issue in cycle_report["issues"])


def test_store_round_trip(tmp_path):
    store = OntologyStore(str(tmp_path / "ontology"))
    created = store.create("示例本体", SAMPLE.encode(), "sample.ttl")
    ontology_id = created["id"]

    assert [item["id"] for item in store.list()] == [ontology_id]
    detail = store.get_detail(ontology_id)
    assert detail is not None
    assert detail["stats"]["classes"] == 3

    report = store.validate(ontology_id)
    assert report is not None and report["ok"] is True
    assert store.export(ontology_id, "ttl")[2] == "ttl"
    assert store.export(ontology_id, "rdf")[2] == "rdf"
    assert store.graph(ontology_id) is not None

    assert store.delete(ontology_id) is True
    assert store.list() == []
    assert store.get_detail(ontology_id) is None


def test_routes_import_query_export_delete(tmp_path):
    app = FastAPI()
    app.include_router(
        create_ontology_routes(SimpleNamespace(working_dir=str(tmp_path)), api_key=None)
    )
    client = TestClient(app)

    response = client.post(
        "/ontology/import",
        files={"file": ("sample.ttl", SAMPLE.encode(), "text/turtle")},
        data={"name": "Demo"},
    )
    assert response.status_code == 200
    ontology_id = response.json()["id"]

    listing = client.get("/ontology")
    assert listing.status_code == 200
    assert listing.json()["ontologies"][0]["id"] == ontology_id

    detail = client.get(f"/ontology/{ontology_id}")
    assert detail.status_code == 200
    assert detail.json()["stats"]["classes"] == 3

    validation = client.post(f"/ontology/{ontology_id}/validate")
    assert validation.status_code == 200
    assert validation.json()["ok"] is True

    sparql = "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> " \
        "SELECT ?c WHERE { ?c rdfs:subClassOf <http://example.com/onto#Company> }"
    query = client.post(
        f"/ontology/{ontology_id}/query", json={"query": sparql, "limit": 50}
    )
    assert query.status_code == 200
    assert query.json()["variables"] == ["c"]
    assert any("Supplier" in row["c"] for row in query.json()["rows"])

    ask = client.post(
        f"/ontology/{ontology_id}/query", json={"query": "ASK { ?s ?p ?o }"}
    )
    assert ask.status_code == 200
    assert ask.json()["boolean"] is True

    export = client.get(f"/ontology/{ontology_id}/export?format=ttl")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/turtle")

    assert client.delete(f"/ontology/{ontology_id}").status_code == 200
    assert client.get(f"/ontology/{ontology_id}").status_code == 404


def test_routes_reject_bad_input(tmp_path):
    app = FastAPI()
    app.include_router(
        create_ontology_routes(SimpleNamespace(working_dir=str(tmp_path)), api_key=None)
    )
    client = TestClient(app)

    bad = client.post(
        "/ontology/import", files={"file": ("bad.ttl", b"not rdf", "text/turtle")}
    )
    assert bad.status_code == 400

    missing = client.get("/ontology/does-not-exist")
    assert missing.status_code == 404
