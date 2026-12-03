"""Transport schema for independent, evidence-bound AI votes."""
from copy import deepcopy
import json

from jsonschema import Draft202012Validator

from ..qa.research_release import FIELDS

SCHEMA_VERSION = "product-fact-review/1"
PROMPT_VERSION = "amazon-es-source-audit/1"
RULE_VERSION = "amazon-es-evidence-verifier/1"
PACKET_VERSION = "amazon-es-evidence-packet/1"
PASS = "AI_PASS"
PARTIAL = "AI_PARTIAL"
HOLD = "AI_HOLD"
UNCERTAIN = "AI_UNCERTAIN"
PENDING = "AI_PENDING"
ADMITTED = frozenset({PASS, PARTIAL})
OWNERS = ("CURRENT_PRODUCT", "PARENT_SERIES", "OTHER_VARIANT", "RECOMMENDATION",
          "COMPARISON", "BRAND_MARKETING", "UNKNOWN")
LANGUAGES = ("ES", "EN", "MIXED", "UNKNOWN")
FACT_TYPES = (
    "IDENTITY", "MODEL", "VARIATION", "MATERIAL", "NET_CONTENT", "CAPACITY",
    "WEIGHT", "DIMENSIONS", "POWER", "VOLTAGE", "SALES_QUANTITY", "PACKAGE_QUANTITY",
    "QUANTITY_PER_PACKAGE", "TOTAL_QUANTITY", "PRICE_UNIT", "APPLICATION",
    "COMPATIBILITY", "FUNCTION", "USE_CONDITION", "SAFETY_RESTRICTION", "NEGATION",
)


def _object(properties, optional=()):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            "required": [key for key in properties if key not in optional]}


def _enum(*values):
    return {"enum": list(values)}


def _array(item, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum}


_TEXT = {"type": "string", "minLength": 1}
_STRING = {"type": "string"}
_ID = {"type": "string", "pattern": "^[A-Z][0-9]{3,}$"}
_FIELD = _enum(*FIELDS)
_REF = _object({"evidence_id": _ID, "quote": _TEXT,
                "offset": {"type": "integer", "minimum": 0}}, optional=("offset",))
_FIELD_REVIEW = _object({"status": _enum("VERIFIED", "SOURCE_MISSING", "WITHHELD", "UNRESOLVED"),
                         "references": _array(_REF)})
_FACT = _object({
    "fact_id": _ID, "asin": {"type": "string", "pattern": "^[A-Z0-9]{10}$"},
    "subject": _enum(*OWNERS), "fact_type": _enum(*FACT_TYPES),
    "value": {"type": ["string", "number"]}, "unit": _STRING, "source_field": _FIELD,
    "source_language": _enum(*LANGUAGES),
    "reference": _REF, "applicable_variation": _STRING,
    "scope": _enum("PRODUCT", "SALES_PACKAGE", "PER_PACKAGE", "TOTAL", "PRICE_UNIT", "OTHER"),
    "criticality": _enum("CRITICAL", "NON_CRITICAL"), "status": _enum("VERIFIED", "DISPUTED"),
})
_FINDING = _object({"kind": _enum("CONFLICT", "SCOPE", "PACKAGE_HIERARCHY", "MISSING_EVIDENCE"),
                    "rule_code": _STRING, "critical": {"type": "boolean"},
                    "reason": _TEXT, "references": _array(_REF, 1)})
_WITHHELD = _object({"field": _FIELD, "reason": _TEXT, "references": _array(_REF, 1)})

REVIEW_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    **_object({
        "asin": {"type": "string", "pattern": "^[A-Z0-9]{10}$"},
        "decision": _enum(PASS, PARTIAL, HOLD, UNCERTAIN),
        "identity_verified": {"type": "boolean"}, "variation_verified": {"type": "boolean"},
        "source_language": _enum(*LANGUAGES),
        "fields": _object(dict.fromkeys(FIELDS, _FIELD_REVIEW)),
        "facts": _array(_FACT), "findings": _array(_FINDING), "withheld_fields": _array(_WITHHELD),
        "reviewed_evidence_ids": {**_array(_ID), "uniqueItems": True},
        "packet_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "model": _TEXT, "prompt_version": {"const": PROMPT_VERSION},
        "review_schema_version": {"const": SCHEMA_VERSION}, "reason": _TEXT,
    }),
}
_VALIDATOR = Draft202012Validator(REVIEW_SCHEMA)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("AI_RESPONSE_DUPLICATE_KEY")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("AI_RESPONSE_NONFINITE_JSON")


def parse_vote(value):
    data = json.loads(value, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    failure = next(_VALIDATOR.iter_errors(data), None)
    if failure:
        path = ".".join(map(str, failure.absolute_path))
        raise ValueError(f"AI_RESPONSE_SCHEMA:{path}:{failure.validator}")
    return data


def bind_vote(result, packet, model):
    """Transport envelope used only for explicitly simulated fixture votes."""
    return {**deepcopy(result), "asin": packet["asin"], "model": model,
            "packet_sha256": packet["packet_sha256"], "prompt_version": PROMPT_VERSION,
            "review_schema_version": SCHEMA_VERSION}
