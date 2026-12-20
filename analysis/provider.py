"""Single Responses exchange, with no persistence, retries or operational actions.

Transport is mandatory: this stage has no default path to a live provider.
Callers must authorize evidence and reserve funds before entry. A possibly sent
result must not be retried automatically; usage is evidence, not a ledger charge.
"""

from dataclasses import dataclass, field
import json

import httpx
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from .evidence import MAX_EVIDENCE_CHARACTERS, _Redactor
from .prompts import PROMPT_VERSION, SYSTEM_PROMPT
from .schema import (ASSESSMENT_SCHEMA_VERSION, assessment_json_schema,
                     validate_assessment, validate_coverage, validate_version_identifier)

ENDPOINT = "https://api.openai.com/v1/responses"


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class ProviderResult:
    status: str
    send_state: str
    usage_status: str = "unavailable"
    usage: Usage | None = None
    assessment: dict | None = field(default=None, repr=False)
    model_id: str = ""
    prompt_version: str = PROMPT_VERSION
    schema_version: str = ASSESSMENT_SCHEMA_VERSION


def validate_usage(value):
    """Validate billing counts independently of assessment parsing."""
    try:
        counts = (value["input_tokens"], value["input_tokens_details"]["cached_tokens"],
                  value["output_tokens"], value["total_tokens"])
        if any(type(n) is not int or n < 0 for n in counts):
            return None
        incoming, cached, outgoing, total = counts
        if cached > incoming or total != incoming + outgoing:
            return None
        return Usage(*counts)
    except (KeyError, TypeError):
        return None


@sensitive_variables()
def _assessment(payload, redaction):
    if payload.get("status") != "completed":
        return "incomplete", None
    output = payload.get("output")
    if not isinstance(output, list):
        return "invalid_response", None
    messages = []
    for item in output:
        if not isinstance(item, dict):
            return "invalid_response", None
        # Reasoning metadata may accompany a single final assistant message.
        if item.get("type") == "reasoning":
            continue
        if (item.get("type") != "message" or item.get("role") != "assistant"
                or item.get("status") != "completed" or not isinstance(item.get("content"), list)):
            return "invalid_response", None
        messages.extend(item["content"])
    if any(isinstance(part, dict) and part.get("type") == "refusal" for part in messages):
        return "refused", None
    if len(messages) != 1 or not isinstance(messages[0], dict) or messages[0].get("type") != "output_text":
        return "invalid_response", None
    redactor = _Redactor(redaction)
    try:
        assessment = json.loads(messages[0]["text"])
        validate_assessment(assessment)
        for key, value in assessment.items():
            if key in ("category", "priority", "confidence"):
                continue
            if isinstance(value, list):
                assessment[key] = [redactor.redact(text) for text in value]
            else:
                assessment[key] = redactor.redact(value)
        validate_assessment(assessment)
        return "completed", assessment
    except (ValueError, KeyError, TypeError, RecursionError, ValidationError):
        return "invalid_response", None
    finally:
        redactor.close()


@sensitive_variables()
def evaluate(*, fragments, coverage, redaction, model_id, max_output_tokens,
             token, transport):
    """Consume only temporary reviewed fragments. Errors never contain input.

    Connect/pool failures prove no HTTP request was sent. Write/read failures
    leave sending uncertain. HTTP responses prove sending, never zero billing.
    No result or exception retains an HTTP request, body or credential.
    """
    validate_version_identifier(model_id)
    if (type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 100_000
            or not isinstance(token, str) or not token or not all('!' <= c <= '~' for c in token)
            or not isinstance(transport, httpx.BaseTransport) or not redaction.entities_reviewed):
        raise ValueError("Explicit valid provider configuration and reviewed redaction are required.")
    validate_coverage(coverage)
    redactor = _Redactor(redaction)
    try:
        texts = [redactor.redact(fragment.text) for fragment in fragments]
        if not texts or any(not text for text in texts) or sum(map(len, texts)) > MAX_EVIDENCE_CHARACTERS:
            raise ValueError("Bounded useful redacted evidence is required.")
        safe_coverage = dict(coverage)
        safe_coverage["limitations"] = [redactor.redact(text) for text in coverage["limitations"]]
        validate_coverage(safe_coverage)
        body = {
            "model": model_id, "store": False, "tools": [], "tool_choice": "none",
            "max_output_tokens": max_output_tokens,
            "instructions": SYSTEM_PROMPT,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": json.dumps({
                "evidence": texts, "coverage": safe_coverage,
            })}]}],
            "text": {"format": {"type": "json_schema", "name": ASSESSMENT_SCHEMA_VERSION.replace('-', '_'),
                                "strict": True, "schema": assessment_json_schema()}},
        }
    finally:
        redactor.close()
    status, send_state = "transport_error", "possibly_sent"
    try:
        with httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(30)) as client:
            response = client.post(ENDPOINT, json=body, headers={"Authorization": f"Bearer {token}"})
    except (httpx.ConnectTimeout, httpx.PoolTimeout):
        status, send_state = "timeout_before_send", "not_sent"
    except httpx.ConnectError:
        send_state = "not_sent"
    except httpx.TimeoutException:
        status = "timeout_after_possible_send"
    except httpx.RequestError:
        pass
    else:
        if response.status_code != 200:
            return ProviderResult("http_error", "sent", model_id=model_id)
        try:
            payload = response.json()
        except (ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict):
            return ProviderResult("invalid_response", "sent", model_id=model_id)
        usage = validate_usage(payload.get("usage"))
        status, assessment = _assessment(payload, redaction)
        if payload.get("model") != model_id:
            status, assessment = "invalid_response", None
        return ProviderResult(status, "sent", "valid" if usage else "invalid", usage,
                              assessment, model_id)
    return ProviderResult(status, send_state, model_id=model_id)
