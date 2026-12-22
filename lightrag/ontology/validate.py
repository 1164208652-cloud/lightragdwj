"""Structural checks for a TBox model produced by ``extract_tbox``.

These are schema (TBox) checks only: a property with no domain/range, a class
with no label, a restriction pointing at a property the ontology never declares,
a subclass cycle. Instance (ABox) validation is out of scope: the ontology tab
holds no individuals.
"""

from __future__ import annotations

from typing import Any


def _issue(severity: str, code: str, subject: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "subject": subject, "message": message}


def _find_cycles(classes: list[dict[str, Any]]) -> set[str]:
    """Classes that take part in a subclass cycle (including a self-loop)."""
    parents = {c["iri"]: list(c.get("parents") or []) for c in classes}
    flagged: set[str] = set()
    for start in parents:
        stack = [start]
        seen: set[str] = set()
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            for parent in parents.get(node, []):
                if parent == start:
                    flagged.add(start)
                elif parent in parents and parent not in seen:
                    stack.append(parent)
    return flagged


def validate_tbox(model: dict[str, Any]) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    classes = model.get("classes") or []
    properties = model.get("properties") or []
    constraints = model.get("constraints") or []

    class_iris = {c.get("iri") for c in classes}
    property_iris = {p.get("iri") for p in properties}

    for cls in classes:
        iri = cls.get("iri", "")
        if not cls.get("labels"):
            issues.append(
                _issue("warning", "missing_label", iri, "Class has no rdfs:label")
            )
        for parent in cls.get("parents") or []:
            if parent not in class_iris:
                issues.append(
                    _issue(
                        "warning",
                        "unknown_parent",
                        iri,
                        f"Superclass {parent} is not declared in this ontology",
                    )
                )

    for iri in sorted(_find_cycles(classes)):
        issues.append(
            _issue("error", "subclass_cycle", iri, "Class takes part in a subclass cycle")
        )

    for prop in properties:
        iri = prop.get("iri", "")
        kind = prop.get("kind")
        if kind in ("object", "data"):
            if not (prop.get("domain") or []):
                issues.append(
                    _issue("warning", "missing_domain", iri, "Property has no rdfs:domain")
                )
            if not (prop.get("range") or []):
                issues.append(
                    _issue("warning", "missing_range", iri, "Property has no rdfs:range")
                )
        if kind == "object":
            for range_iri in prop.get("range") or []:
                if range_iri not in class_iris:
                    issues.append(
                        _issue(
                            "warning",
                            "unknown_range_class",
                            iri,
                            f"Range {range_iri} is not declared as a class",
                        )
                    )
        for domain_iri in prop.get("domain") or []:
            if domain_iri not in class_iris:
                issues.append(
                    _issue(
                        "warning",
                        "unknown_domain_class",
                        iri,
                        f"Domain {domain_iri} is not declared as a class",
                    )
                )

    for constraint in constraints:
        cls_iri = constraint.get("class") or ""
        prop_iri = constraint.get("property")
        if prop_iri and prop_iri not in property_iris:
            issues.append(
                _issue(
                    "error",
                    "unknown_constraint_property",
                    cls_iri,
                    f"Restriction references undeclared property {prop_iri}",
                )
            )
        if cls_iri and cls_iri not in class_iris:
            issues.append(
                _issue(
                    "error",
                    "unknown_constraint_class",
                    cls_iri,
                    "Restriction is attached to an undeclared class",
                )
            )

    errors = sum(1 for issue in issues if issue["severity"] == "error")
    warnings = sum(1 for issue in issues if issue["severity"] == "warning")
    return {
        "ok": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "issues": issues,
    }
