"""HTTP routes for the ontology tab.

These routes are independent of the knowledge graph: they read and write only the
ontology store under ``<working_dir>/ontology`` and never touch the graph,
the vector stores, document status or the query pipeline.

Import is RDF/OWL only (Turtle, RDF/XML, JSON-LD, N-Triples); SQLite is not an
ontology format and is not accepted.
"""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from lightrag.ontology import SUPPORTED_FORMATS, OntologyImportError, OntologyStore
from lightrag.utils import logger

from ..utils_api import get_combined_auth_dependency

MAX_ONTOLOGY_BYTES = int(os.getenv("ONTOLOGY_MAX_BYTES", str(20 * 1024 * 1024)))
MAX_QUERY_CHARS = 4000
DEFAULT_ROW_LIMIT = 200


class SparqlQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(DEFAULT_ROW_LIMIT, ge=1, le=1000)


def _stringify(value):
    return None if value is None else str(value)


def create_ontology_routes(rag, api_key: str | None = None):
    # Fresh router per call, same reason as create_graph_routes: a module-level
    # instance accumulates duplicate routes across create_app invocations.
    router = APIRouter(tags=["ontology"])
    combined_auth = get_combined_auth_dependency(api_key)
    store = OntologyStore(os.path.join(rag.working_dir, "ontology"))

    @router.get("/ontology", dependencies=[Depends(combined_auth)])
    async def list_ontologies():
        return {
            "ontologies": store.list(),
            "supported_formats": SUPPORTED_FORMATS,
        }

    @router.get("/ontology/formats", dependencies=[Depends(combined_auth)])
    async def ontology_formats():
        return {"supported_formats": SUPPORTED_FORMATS}

    @router.post("/ontology/import", dependencies=[Depends(combined_auth)])
    async def import_ontology(
        file: Annotated[UploadFile, File()],
        name: Annotated[str | None, Form()] = None,
    ):
        filename = file.filename or ""
        payload = await file.read()
        if not payload:
            raise HTTPException(status_code=400, detail="The uploaded file is empty")
        if len(payload) > MAX_ONTOLOGY_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"The file is {len(payload)} bytes; the limit is "
                    f"{MAX_ONTOLOGY_BYTES} (ONTOLOGY_MAX_BYTES)"
                ),
            )
        try:
            detail = store.create(name or filename, payload, filename)
        except OntologyImportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.error("Ontology import failed: %s", exc)
            raise HTTPException(status_code=500, detail="Ontology import failed") from exc
        return detail

    @router.get("/ontology/{ontology_id}", dependencies=[Depends(combined_auth)])
    async def get_ontology(ontology_id: str):
        detail = store.get_detail(ontology_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Ontology not found")
        return detail

    @router.delete("/ontology/{ontology_id}", dependencies=[Depends(combined_auth)])
    async def delete_ontology(ontology_id: str):
        if not store.delete(ontology_id):
            raise HTTPException(status_code=404, detail="Ontology not found")
        return {"deleted": True, "id": ontology_id}

    @router.get("/ontology/{ontology_id}/export", dependencies=[Depends(combined_auth)])
    async def export_ontology(
        ontology_id: str,
        format: str = Query("ttl", pattern="^(ttl|rdf|jsonld|nt)$"),
    ):
        exported = store.export(ontology_id, format)
        if exported is None:
            raise HTTPException(status_code=404, detail="Ontology not found")
        payload, media_type, extension = exported
        filename = f"{ontology_id}.{extension}"
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.post("/ontology/{ontology_id}/validate", dependencies=[Depends(combined_auth)])
    async def validate_ontology(ontology_id: str):
        report = store.validate(ontology_id)
        if report is None:
            raise HTTPException(status_code=404, detail="Ontology not found")
        return report

    @router.post("/ontology/{ontology_id}/query", dependencies=[Depends(combined_auth)])
    async def query_ontology(ontology_id: str, request: SparqlQueryRequest):
        graph = store.graph(ontology_id)
        if graph is None:
            raise HTTPException(status_code=404, detail="Ontology not found")
        try:
            result = graph.query(request.query)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"SPARQL error: {exc}") from exc

        result_type = str(getattr(result, "type", "")).upper()
        if result_type == "ASK":
            return {"type": "ASK", "boolean": bool(result.askAnswer), "variables": [], "rows": []}
        if result_type not in ("SELECT", ""):
            raise HTTPException(
                status_code=400,
                detail=f"Only SELECT and ASK queries are supported (got {result_type})",
            )
        variables = [str(variable) for variable in (result.vars or [])]
        rows = []
        for row in result:
            rows.append(
                {str(variable): _stringify(row[variable]) for variable in (result.vars or [])}
            )
            if len(rows) >= request.limit:
                break
        return {"type": "SELECT", "variables": variables, "rows": rows}

    return router
