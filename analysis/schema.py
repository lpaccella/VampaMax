"""Closed assessment output and durable coverage metadata.

All prose must already be redacted summaries. Shape validation is not redaction;
temporary evidence preparation and provider-output redaction belong to 6.12–6.13.
Errors deliberately omit supplied values. Neither schema accepts document text,
URLs, credentials, a human review state or a confirmed-exposure flag.
"""

from copy import deepcopy
import re

from django.core.exceptions import ValidationError


ASSESSMENT_SCHEMA_VERSION = "assessment-1"
CATEGORIES = (
    "credentials_secrets", "internal_information", "personal_customer_data",
    "sensitive_code_backups", "infrastructure", "confidentiality_marking",
    "contracts_commercial_information", "other",
)
PRIORITIES = ("low", "medium", "high", "critical")
CONFIDENCES = ("low", "medium", "high")


def _object(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _summary_list():
    return {"type": "array", "maxItems": 10,
            "items": {"type": "string", "minLength": 1, "maxLength": 500}}


ASSESSMENT_SCHEMA = _object({
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "description": {"type": "string", "minLength": 1, "maxLength": 1500},
    "priority": {"type": "string", "enum": list(PRIORITIES)},
    "confidence": {"type": "string", "enum": list(CONFIDENCES)},
    "relationship_evidence": _summary_list(),
    "risk_evidence": _summary_list(),
    "uncertainties": _summary_list(),
    "proposed_review": _summary_list(),
})

# Page codes mirror processor/protocol.py and content/results.py. This snapshot
# stores metadata only, never the transient PageRead.text or download checkpoint.
_PAGE_CAUSES = (
    "read", "truncated", "illegible", "insufficient_native_text", "limit_reached",
    "not_processed", "corrupt", "timeout", "memory_limit", "space_limit", "ocr_failed",
)
COVERAGE_SCHEMA = _object({
    "basis": {"type": "string", "enum": ["indexed_metadata", "content"]},
    "page_count": {"type": ["integer", "null"], "minimum": 1},
    "pages_read": {"type": ["integer", "null"], "minimum": 0},
    "partial": {"type": "boolean"},
    "details_truncated": {"type": "boolean"},
    "pages": {"type": "array", "maxItems": 1000, "items": _object({
        "number": {"type": "integer", "minimum": 1},
        "method": {"type": ["string", "null"], "enum": ["native", "ocr", None]},
        "quality": {"type": ["string", "null"], "enum": ["low", "normal", "unknown", None]},
        "cause": {"type": "string", "enum": list(_PAGE_CAUSES)},
    })},
    "limits": {"type": "array", "maxItems": 2, "items": {
        "type": "string", "enum": ["characters", "estimated_tokens"],
    }},
    "limitations": _summary_list(),
})


def assessment_json_schema():
    """Return an independent provider-contract copy with every field required."""
    return deepcopy(ASSESSMENT_SCHEMA)


def validate_version_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
        raise ValidationError("A short version identifier is required.")


def _validate(value, schema, path):
    kinds = schema["type"]
    kinds = [kinds] if isinstance(kinds, str) else kinds
    types = {"object": dict, "array": list, "string": str,
             "integer": int, "boolean": bool, "null": type(None)}
    if not any(type(value) is types[kind] for kind in kinds):
        raise ValidationError(f"Invalid type at {path}.")
    if "enum" in schema and value not in schema["enum"]:
        raise ValidationError(f"Unknown choice at {path}.")
    if value is None:
        return
    if type(value) is dict:
        if set(value) != set(schema["required"]):
            raise ValidationError(f"Missing or extra fields at {path}.")
        for key, child in schema["properties"].items():
            _validate(value[key], child, f"{path}.{key}")
    elif type(value) is list:
        if len(value) > schema["maxItems"]:
            raise ValidationError(f"Too many entries at {path}.")
        for item in value:
            _validate(item, schema["items"], f"{path}[]")
    elif type(value) is str:
        if (not value.strip() or len(value) < schema.get("minLength", 0)
                or len(value) > schema.get("maxLength", 10000)):
            raise ValidationError(f"Invalid summary length at {path}.")
    elif type(value) is int and value < schema.get("minimum", 0):
        raise ValidationError(f"Invalid count at {path}.")


def validate_assessment(value):
    _validate(value, ASSESSMENT_SCHEMA, "assessment")


def validate_coverage(value):
    _validate(value, COVERAGE_SCHEMA, "coverage")
    if len(set(value["limits"])) != len(value["limits"]):
        raise ValidationError("Coverage limits must be unique.")
    if value["basis"] == "indexed_metadata":
        if (value["page_count"] is not None or value["pages_read"] is not None
                or value["pages"] or value["details_truncated"] or value["limits"]):
            raise ValidationError("Indexed metadata cannot claim document page coverage.")
        if not value["limitations"]:
            raise ValidationError("Indexed-only evidence requires a reading limitation.")
        return
    total, read = value["page_count"], value["pages_read"]
    if total is None or read is None or read > total:
        raise ValidationError("Content coverage requires consistent page counts.")
    numbers = [page["number"] for page in value["pages"]]
    if len(set(numbers)) != len(numbers) or any(number > total for number in numbers):
        raise ValidationError("Coverage pages must be unique and within the document.")
    readable = sum(page["cause"] in ("read", "truncated") for page in value["pages"])
    if readable > read or (not value["details_truncated"] and readable != read):
        raise ValidationError("Page details must agree with the reading count.")
    for page in value["pages"]:
        if page["cause"] in ("read", "truncated") and page["method"] is None:
            raise ValidationError("A read page requires its extraction method.")
    incomplete = read < total or bool(value["limits"]) or any(
        page["cause"] != "read" for page in value["pages"]
    )
    if incomplete and not value["partial"]:
        raise ValidationError("Incomplete reading must be marked partial.")
    if (value["partial"] or value["details_truncated"]) and not value["limitations"]:
        raise ValidationError("Partial or abbreviated coverage requires a reading limitation.")
