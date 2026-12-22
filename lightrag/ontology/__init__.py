"""TBox (ontology model) support: import, store, validate.

The ontology tab is an independent feature: it has its own storage, its own API
routes and its own WebUI tab, and it does not read or write the knowledge graph
or take part in retrieval.
"""

from .importers import SUPPORTED_FORMATS, OntologyImportError, parse_ontology
from .model import extract_tbox
from .store import OntologyStore
from .validate import validate_tbox

__all__ = [
    "SUPPORTED_FORMATS",
    "OntologyImportError",
    "OntologyStore",
    "extract_tbox",
    "parse_ontology",
    "validate_tbox",
]
