"""Typed evidence requirements for explicit measures and usage restrictions."""
import re

from ..qa.research_facts import restriction_clauses
from ..qa.research_release import normalized

# These patterns find explicit claims worth proving. They never adjudicate
# package hierarchy or infer a missing fact from an adjacent number.
_MEASURES = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(mg|kg|g|ml|cl|l|mm|cm|m|kw|w|v|"
                      r"gramos?|mililitros?|litros?|vatios?|voltios?|piezas?|hojas?|rollos?|"
                      r"paquetes?|unidades?|packs?)\b", re.I)
_SAFETY = re.compile(r"\b(?:no perforar ni tirar al fuego|vigilancia directa de (?:un )?adulto|"
                    r"for external use only|keep (?:out of reach|away from)[^.!?;]+|"
                    r"(?:do not|never) [^.!?;]+)\b")
_BUYING_FIELDS = {"title_es_raw", "selected_variation_raw"}


def source_obligations(sections):
    result = []
    for section in sections:
        if section["ownership"] != "CURRENT_PRODUCT" or section["visibility"] == "HIDDEN":
            continue
        key = section["evidence_id"]
        original = section["source_text"]
        source = normalized(original)
        safety = set(restriction_clauses(source))
        safety.update(match[0].strip() for match in _SAFETY.finditer(source))
        result.extend({"evidence_id": key, "kind": "RESTRICTION", "anchor": quote} for quote in sorted(safety))
        if section["field"] in _BUYING_FIELDS:
            result.extend({"evidence_id": key, "kind": "MEASURE", "value": m[1], "unit": m[2]}
                          for m in _MEASURES.finditer(original))
    return result
