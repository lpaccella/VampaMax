"""Offline comparison protocol. Never constructs a network transport or reads credentials."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
from time import monotonic

import httpx
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from analysis.evidence import EvidenceFragment, RedactionPlan
from analysis.prompts import PROMPT_VERSION, SYSTEM_PROMPT
from analysis.provider import ENDPOINT, evaluate
from analysis.schema import ASSESSMENT_SCHEMA_VERSION, CATEGORIES, assessment_json_schema, validate_coverage

CORPUS = Path(__file__).resolve().parents[2] / "fixtures" / "model_evaluation.json"
MODELS = ("fictional-model-a", "fictional-model-b")
RATES = {model: {"input": "1", "output": "2"} for model in MODELS}

HELP = """Compare two fictional model runs on identical examples; simulation is the default.
No network transport, real credentials, database writes, transcripts or assessment prose
are retained. Output contains identifiers, counts, metrics and numeric measurements only.
Labels and scripted reviews are fictional analyst decisions, not measured human reviews.
Development and evaluation are reported separately. No production winner or acceptance
threshold is inferred. Precision uses flagged predictions with a matching reference
category. False positives and omissions use binary flags; attribution compares separate
review annotations. Useful findings require a correctly flagged, correctly attributed,
reference-useful item and a useful review. Rates are USD per million tokens, with cached
input charged conservatively at the input rate. Missing measurements remain null.

--run-approved ID --manifest PATH rehearses an exact authorization. This step accepts
transport='mock' only; real execution remains disabled, including with a valid manifest.
An injected httpx.MockTransport factory is supported through Command(transport_factory=,
review_provider=), never through an import path or network fallback. Injected results have
no review annotations unless review_provider supplies them; annotation code receives the
validated result in memory and must represent independent human review in a future live run.
A manifest is a closed JSON object (no credentials or evidence), for example:
{
 "id":"fictional-run-1", "account":"fictional-account", "transport":"mock",
 "endpoint":"https://api.openai.com/v1/responses",
 "approved_by":"fictional-owner", "approved_at":"2026-12-19T00:00:00+00:00",
 "expires_at":"2026-12-20T00:00:00+00:00", "retention_verified":true,
 "corpus_sha256":"<SHA256 of the exact bundled JSON file>",
 "split":"evaluation", "sample_ids":["<every selected ID in corpus order>"],
 "models":["fictional-model-a","fictional-model-b"],
 "prompt_version":"assessment-prompt-1", "schema_version":"assessment-1",
 "rates":{"fictional-model-a":{"input":"1","output":"2"},
          "fictional-model-b":{"input":"1","output":"2"}},
 "max_calls":20, "max_input_tokens":16000, "max_output_tokens":512,
 "max_total_tokens":330240, "max_call_usd":"0.017024",
 "max_total_usd":"0.340480", "max_seconds":120
}
The corpus digest, sample order, split, both models, account, endpoint, prompt/schema,
retention, UTC validity and all positive finite limits must match before any call.
Whole-run worst-case calls/tokens/cost must fit; caps are charged BEFORE each mock send
and never released on unknown billing. Expiry/time/cumulative caps are checked again
before each send. Token caps are conservative simulation envelopes, not real tokenizer
proof. Reusing an ID does not authorize live expenditure: limits cover one offline
invocation only. Durable approval claims, account/model access, verified real prices,
retention, tokenizer bounds and economic ledger integration belong to a separately
approved live step. No live authorization is accepted by this command.
"""


def fail():
    raise CommandError("Invalid comparison corpus, authorization or limits; no supplied values are disclosed.")


def read_json(path):
    try:
        raw = Path(path).read_bytes()
        if len(raw) > 1_000_000:
            fail()
        def unique(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    fail()
                value[key] = item
            return value
        return json.loads(raw, object_pairs_hook=unique), raw
    except (OSError, ValueError, RecursionError):
        fail()


def usd(value):
    try:
        if not isinstance(value, str):
            fail()
        result = Decimal(value)
        if (not result.is_finite() or result <= 0 or result >= Decimal('1000000')
                or result != result.quantize(Decimal("0.000001"))):
            fail()
        return result
    except InvalidOperation:
        fail()


def review_valid(review):
    if not isinstance(review, dict) or set(review) != {"flagged", "attributed", "useful", "human_seconds"}:
        fail()
    if any(type(review[k]) not in (bool, type(None)) for k in ("flagged", "attributed", "useful")):
        fail()
    seconds = review["human_seconds"]
    if seconds is not None and (type(seconds) not in (int, float) or not 0 <= seconds < 86400):
        fail()


def load_corpus():
    corpus, raw = read_json(CORPUS)
    try:
        if corpus["version"] != "model-evaluation-1":
            fail()
        seen, texts = set(), set()
        for item in corpus["examples"]:
            if item["id"] in seen or item["fragment"] in texts or item["split"] not in ("development", "evaluation"):
                fail()
            seen.add(item["id"]); texts.add(item["fragment"])
            if not isinstance(item["fragment"], str) or not 1 <= len(item["fragment"]) <= 500:
                fail()
            validate_coverage(item["coverage"])
            gold = item["human_labels"]
            if gold["category"] not in CATEGORIES or any(type(gold[k]) is not bool for k in ("flagged", "attributed", "useful")):
                fail()
            if gold["useful"] and not (gold["flagged"] and gold["attributed"]):
                fail()
            for model in MODELS:
                simulation = item["simulations"][model]
                if simulation["category"] not in CATEGORIES:
                    fail()
                review_valid(simulation["review"])
        if {item["split"] for item in corpus["examples"]} != {"development", "evaluation"}:
            fail()
    except (KeyError, TypeError, ValidationError):
        fail()
    return corpus, hashlib.sha256(raw).hexdigest()


def ratio(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None,
            "status": "measured" if denominator else "zero_denominator"}


def metrics(rows, examples):
    gold = {item["id"]: item["human_labels"] for item in examples}
    scored = [r for r in rows if r["review"]["flagged"] is not None and r["category"] is not None]
    tp = sum(r["review"]["flagged"] and gold[r["sample_id"]]["flagged"] for r in scored)
    fp = sum(r["review"]["flagged"] and not gold[r["sample_id"]]["flagged"] for r in scored)
    fn = sum(not r["review"]["flagged"] and gold[r["sample_id"]]["flagged"] for r in scored)
    negatives = sum(not gold[r["sample_id"]]["flagged"] for r in scored)
    positives = sum(gold[r["sample_id"]]["flagged"] for r in scored)
    attributable = [r for r in rows if r["review"]["attributed"] is not None]
    seconds = [r["review"]["human_seconds"] for r in rows if r["review"]["human_seconds"] is not None]
    costs = [Decimal(r["cost_usd"]) for r in rows if r["cost_usd"] is not None]
    useful = sum(r["review"]["flagged"] is True and gold[r["sample_id"]]["flagged"]
                 and r["review"]["attributed"] is True and gold[r["sample_id"]]["attributed"]
                 and r["review"]["useful"] is True and gold[r["sample_id"]]["useful"] for r in rows)
    category_precision = {}
    for category in CATEGORIES:
        predictions = [r for r in scored if r["review"]["flagged"] and r["category"] == category]
        correct = sum(gold[r["sample_id"]]["flagged"] and gold[r["sample_id"]]["category"] == category for r in predictions)
        category_precision[category] = ratio(correct, len(predictions))
    complete_cost = len(costs) == len(examples)
    complete_useful = len(rows) == len(examples) and all(r["review"]["useful"] is not None and r["review"]["flagged"] is not None and r["review"]["attributed"] is not None for r in rows)
    total = sum(costs, Decimal(0))
    return {"items": len(examples), "returned": len(rows), "missing_classification": len(examples)-len(scored),
            "true_positives": tp, "false_positives": fp, "omissions": fn,
            "precision_by_category": category_precision, "false_positive_rate": ratio(fp, negatives),
            "omission_rate": ratio(fn, positives),
            "attribution_accuracy": ratio(sum(r["review"]["attributed"] == gold[r["sample_id"]]["attributed"] for r in attributable), len(attributable)),
            "missing_attribution": len(examples)-len(attributable),
            "human_seconds": {"observed_total": sum(seconds), "measured_items": len(seconds),
                              "missing_items": len(examples)-len(seconds), "status": "measured" if len(seconds)==len(examples) else "missing_measurements"},
            "known_cost_usd": str(total), "missing_cost_items": len(examples)-len(costs),
            "cost_per_item_usd": str(total / len(examples)) if complete_cost and examples else None,
            "cost_per_item_status": "measured" if complete_cost and examples else "missing_measurements",
            "useful_findings": useful, "missing_usefulness": not complete_useful,
            "cost_per_useful_finding_usd": str(total / useful) if complete_cost and complete_useful and useful else None,
            "cost_per_useful_status": "missing_measurements" if not complete_cost or not complete_useful else "measured" if useful else "zero_denominator"}


def simulation_input_bound(item):
    """Byte envelope for the fixed fictional request, never a live tokenizer claim."""
    envelope = {"instructions": SYSTEM_PROMPT, "schema": assessment_json_schema(),
                "evidence": [{"page": None, "text": item["fragment"]}], "coverage": item["coverage"]}
    # Include framing and the JSON-inside-JSON escaping used by provider.evaluate.
    return len(json.dumps(json.dumps(envelope)).encode("utf-8")) + 1024


def validate_manifest(manifest, *, run_id, digest, examples, split, now):
    fields = {"id", "account", "transport", "endpoint", "approved_by", "approved_at", "expires_at",
              "retention_verified", "corpus_sha256", "split", "sample_ids", "models", "prompt_version",
              "schema_version", "rates", "max_calls", "max_input_tokens", "max_output_tokens",
              "max_total_tokens", "max_call_usd", "max_total_usd", "max_seconds"}
    try:
        if set(manifest) != fields or not run_id or manifest["id"] != run_id:
            fail()
        if (manifest["account"] != "fictional-account" or manifest["transport"] != "mock"
                or manifest["endpoint"] != ENDPOINT or not isinstance(manifest["approved_by"], str)
                or not manifest["approved_by"].strip() or manifest["retention_verified"] is not True
                or manifest["corpus_sha256"] != digest or manifest["split"] != split
                or manifest["sample_ids"] != [item["id"] for item in examples]
                or manifest["models"] != list(MODELS) or manifest["rates"] != RATES
                or manifest["prompt_version"] != PROMPT_VERSION or manifest["schema_version"] != ASSESSMENT_SCHEMA_VERSION):
            fail()
        dates = [datetime.fromisoformat(manifest[k]) for k in ("approved_at", "expires_at")]
        if any(d.utcoffset() is None or d.utcoffset().total_seconds() != 0 for d in dates) or not dates[0] <= now < dates[1]:
            fail()
        for key in ("max_calls", "max_input_tokens", "max_output_tokens", "max_total_tokens", "max_seconds"):
            if type(manifest[key]) is not int or not 1 <= manifest[key] <= 1_000_000:
                fail()
        if manifest["max_seconds"] > 3000 or manifest["max_input_tokens"] < 16000 or manifest["max_output_tokens"] > 512:
            fail()
        maximum = (Decimal(manifest["max_input_tokens"]) + Decimal(2*manifest["max_output_tokens"])) / 1_000_000
        calls = len(examples) * len(MODELS)
        if any(simulation_input_bound(item) > manifest["max_input_tokens"] for item in examples):
            fail()
        if (calls > manifest["max_calls"] or maximum > usd(manifest["max_call_usd"])
                or calls*maximum > usd(manifest["max_total_usd"])
                or calls*(manifest["max_input_tokens"]+manifest["max_output_tokens"]) > manifest["max_total_tokens"]):
            fail()
    except (KeyError, TypeError, ValueError, OverflowError):
        fail()
    return dates[1], maximum


def simulated_transport(item, model):
    def respond(request):
        category = item["simulations"][model]["category"]
        assessment = {"category": category, "description": "Fictional comparison summary.",
                      "priority": "medium", "confidence": "medium",
                      "relationship_evidence": ["Review fictional company attribution."],
                      "risk_evidence": ["Review the fictional scenario."],
                      "uncertainties": ["Synthetic response; no real quality measurement."],
                      "proposed_review": ["Check the fictional reference annotations."]}
        return httpx.Response(200, json={"model": model, "status": "completed",
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(assessment)}]}],
            "usage": {"input_tokens": 200, "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens": 100, "total_tokens": 300}})
    return httpx.MockTransport(respond)


class Command(BaseCommand):
    help = HELP
    requires_system_checks = []

    def __init__(self, *args, transport_factory=None, review_provider=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.transport_factory = transport_factory
        self.review_provider = review_provider

    def add_arguments(self, parser):
        parser.add_argument("--split", choices=("development", "evaluation", "all"), default="evaluation")
        parser.add_argument("--run-approved", metavar="ID")
        parser.add_argument("--manifest", metavar="PATH")

    @sensitive_variables()
    def handle(self, *args, **options):
        corpus, digest = load_corpus()
        split = options["split"]
        examples = [item for item in corpus["examples"] if split == "all" or item["split"] == split]
        manifest_path, run_id = options.get("manifest"), options.get("run_approved")
        if (manifest_path is None) != (run_id is None):
            fail()
        if manifest_path is not None:
            manifest, _ = read_json(manifest_path)
        else:
            now = timezone.now()
            manifest = dict(id="simulation", account="fictional-account", transport="mock", endpoint=ENDPOINT,
                approved_by="simulation-only", approved_at=now.isoformat(),
                expires_at=(now+timedelta(days=1)).isoformat(), retention_verified=True,
                corpus_sha256=digest, split=split, sample_ids=[item["id"] for item in examples],
                models=list(MODELS), prompt_version=PROMPT_VERSION, schema_version=ASSESSMENT_SCHEMA_VERSION,
                rates=RATES, max_calls=100, max_input_tokens=16000, max_output_tokens=512,
                max_total_tokens=1_000_000, max_call_usd="0.02", max_total_usd="2", max_seconds=120)
        expires, ceiling = validate_manifest(manifest, run_id=run_id or "simulation", digest=digest,
                                             examples=examples, split=split, now=timezone.now())
        # Construct and validate every injected transport before the first exchange.
        transports = []
        try:
            for model in MODELS:
                for item in examples:
                    transport = (self.transport_factory(sample_id=item["id"], model=model)
                                 if self.transport_factory else simulated_transport(item, model))
                    if type(transport) is not httpx.MockTransport:
                        fail()
                    transports.append((model, item, transport))
        except Exception:
            raise CommandError("Mock transport preparation failed; no exchange was attempted.") from None
        started, calls, tokens, committed = monotonic(), 0, 0, Decimal(0)
        rows = {model: [] for model in MODELS}
        stopped = None
        for model, item, transport in transports:
            call_tokens = manifest["max_input_tokens"] + manifest["max_output_tokens"]
            if (timezone.now() >= expires or monotonic()-started >= manifest["max_seconds"]
                    or calls+1 > manifest["max_calls"] or tokens+call_tokens > manifest["max_total_tokens"]
                    or committed+ceiling > usd(manifest["max_total_usd"])):
                stopped = "authorization_limit"
                break
            calls += 1; tokens += call_tokens; committed += ceiling
            try:
                result = evaluate(fragments=(EvidenceFragment(None, item["fragment"]),), coverage=item["coverage"],
                    redaction=RedactionPlan(entities_reviewed=True), model_id=model,
                    max_output_tokens=manifest["max_output_tokens"], token="fictional-comparison-key", transport=transport)
                review = {"flagged": None, "attributed": None, "useful": None, "human_seconds": None}
                if result.status == "completed":
                    if self.review_provider:
                        review = self.review_provider(sample_id=item["id"], model=model, result=result)
                    elif self.transport_factory is None:
                        review = item["simulations"][model]["review"]
                review_valid(review)
            except Exception:
                raise CommandError("Comparison stopped after a possible mock exchange; no retry or input disclosure.") from None
            cost = None
            if result.usage is not None:
                cost = ((Decimal(result.usage.input_tokens) + 2*Decimal(result.usage.output_tokens))/1_000_000).quantize(
                    Decimal("0.000001"), rounding=ROUND_HALF_UP)
            rows[model].append({"sample_id": item["id"], "split": item["split"], "status": result.status,
                "category": result.assessment["category"] if result.assessment else None,
                "review": review, "cost_usd": str(cost) if cost is not None else None,
                "send_state": result.send_state, "usage_status": result.usage_status,
                "usage": {"input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens,
                          "cached_input_tokens": result.usage.cached_input_tokens,
                          "total_tokens": result.usage.total_tokens} if result.usage else None})
            if (result.status != "completed" or result.usage is None
                    or result.usage.input_tokens > manifest["max_input_tokens"]
                    or result.usage.output_tokens > manifest["max_output_tokens"] or cost > ceiling):
                stopped = "incomplete_or_unbounded_usage"
                break
        report = {"mode": "approved_mock" if run_id else "simulation", "corpus_sha256": digest,
            "prompt_version": PROMPT_VERSION, "schema_version": ASSESSMENT_SCHEMA_VERSION,
            "generated_at": timezone.now().astimezone(UTC).isoformat(), "calls": calls,
            "committed_ceiling_usd": str(committed), "stopped": stopped, "thresholds": None,
            "measurement_origin": "fictional_simulation", "rates_usd_per_million": RATES, "models": {}}
        for model in MODELS:
            report["models"][model] = {"rows": rows[model], "splits": {}}
            for partition in ("development", "evaluation"):
                selected = [item for item in examples if item["split"] == partition]
                if selected:
                    report["models"][model]["splits"][partition] = metrics(
                        [row for row in rows[model] if row["split"] == partition], selected)
        self.stdout.write(json.dumps(report, sort_keys=True, allow_nan=False))
