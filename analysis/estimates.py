"""Pure initial-batch arithmetic, without downloads, approvals or ledger writes.

Callers prepare company-scoped, versioned eligibility after checking AI input,
redaction, origin/page permissions and available evidence. Pending items carry
only identities and a reason. No document text, URLs or credentials are retained.
The result is a proposal for later approval, never permission to call a provider.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from enum import StrEnum

from analysis.pricing import (
    PriceConcept, Rate, UnknownPrice, find_rate, nonnegative_decimal, utc_instant,
)


class PendingReason(StrEnum):
    DOWNLOAD_PERMISSION = "download_permission"
    PAGE_DECISION = "page_decision"
    AI_PERMISSION = "ai_permission"
    EVIDENCE_UNAVAILABLE = "evidence_unavailable"


class TokenMethod(StrEnum):
    DECLARED = "declared_range"
    UTF8_APPROXIMATION = "ceil_utf8_bytes_divided_by_four"


class OCRMode(StrEnum):
    NONE = "none"
    LOCAL = "local"
    BILLABLE = "billable"


@dataclass(frozen=True)
class QuantityRange:
    lower: int
    upper: int

    def __post_init__(self):
        if (type(self.lower) is not int or type(self.upper) is not int
                or not 0 <= self.lower <= self.upper):
            raise ValueError("An ordered nonnegative integer range is required.")


@dataclass(frozen=True)
class TokenEstimate:
    quantity: QuantityRange
    method: TokenMethod

    def __post_init__(self):
        if not isinstance(self.quantity, QuantityRange):
            raise ValueError("A token quantity range is required.")
        object.__setattr__(self, "method", TokenMethod(self.method))


def approximate_tokens(redacted_text):
    """Match the processor's UTF-8/4 approximation, without retaining its input.

    This is not a tokenizer or a guaranteed model bound. Supply and enforce a
    separate input cap, covering framing/schema overhead and all instructions.
    """
    if not isinstance(redacted_text, str):
        raise ValueError("Transient redacted text is required.")
    count = (len(redacted_text.encode("utf-8")) + 3) // 4
    return TokenEstimate(QuantityRange(count, count), TokenMethod.UTF8_APPROXIMATION)


@dataclass(frozen=True)
class Workload:
    # Instructions are charged once per call, including each chunk/summary call.
    instructions: TokenEstimate
    evidence: TokenEstimate
    output: QuantityRange
    input_token_cap: int
    output_token_cap: int
    ocr_mode: OCRMode
    ocr_pages: QuantityRange
    ocr_page_cap: int
    # Expected cost is one call. The reservation covers this many total calls,
    # including retries/chunks/summaries, all at the declared caps.
    max_calls: int
    margin_fraction: Decimal
    ocr_model: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "ocr_mode", OCRMode(self.ocr_mode))
        if not all(isinstance(value, TokenEstimate) for value in (self.instructions, self.evidence)):
            raise ValueError("Instruction and evidence token estimates are required.")
        if not all(isinstance(value, QuantityRange) for value in (self.output, self.ocr_pages)):
            raise ValueError("Output and OCR quantity ranges are required.")
        for cap, minimum in (
            (self.input_token_cap, self.instructions.quantity.upper + self.evidence.quantity.upper),
            (self.output_token_cap, self.output.upper),
            (self.ocr_page_cap, self.ocr_pages.upper),
            (self.max_calls, 1),
        ):
            if type(cap) is not int or cap < minimum:
                raise ValueError("Each cap must cover its estimate; at least one call is required.")
        if self.ocr_mode == OCRMode.NONE and self.ocr_page_cap != 0:
            raise ValueError("OCR pages require an explicit local or billable mode.")
        if self.ocr_mode == OCRMode.BILLABLE:
            if not isinstance(self.ocr_model, str) or not self.ocr_model.strip():
                raise ValueError("Billable OCR requires its exact pricing model.")
        elif self.ocr_model is not None:
            raise ValueError("Only billable OCR accepts a pricing model.")
        nonnegative_decimal(self.margin_fraction)


@dataclass(frozen=True)
class EstimateItem:
    resource_id: int
    observation_id: int
    workload: Workload | None = None
    pending_reason: PendingReason | None = None

    def __post_init__(self):
        if any(type(value) is not int or value < 1
               for value in (self.resource_id, self.observation_id)):
            raise ValueError("Persisted resource and observation identities are required.")
        if self.pending_reason is not None:
            object.__setattr__(self, "pending_reason", PendingReason(self.pending_reason))
            if self.workload is not None:
                raise ValueError("Pending items must not include a priced workload.")
        elif not isinstance(self.workload, Workload):
            raise ValueError("An eligible item requires its workload assumptions.")


@dataclass(frozen=True)
class CostRange:
    lower_usd: Decimal
    upper_usd: Decimal


@dataclass(frozen=True)
class ItemEstimate:
    item: EstimateItem
    rates: tuple[Rate, ...]
    missing_prices: tuple[PriceConcept, ...]
    instruction_cost: CostRange | None
    evidence_cost: CostRange | None
    output_cost: CostRange | None
    ocr_cost: CostRange | None
    estimated_cost: CostRange | None
    maximum_ai_usd: Decimal | None
    maximum_ocr_usd: Decimal | None

    def reservation_amounts(self):
        if self.missing_prices:
            raise UnknownPrice("Missing rates prevent a reservation proposal.")
        return {"ai": self.maximum_ai_usd, "ocr": self.maximum_ocr_usd}


@dataclass(frozen=True)
class BatchEstimate:
    company_id: int
    model: str
    priced_at: datetime
    eligible: tuple[ItemEstimate, ...]
    pending: tuple[EstimateItem, ...]
    estimated_cost: CostRange | None
    maximum_reservable_usd: Decimal | None

    @property
    def pricing_complete(self):
        return bool(self.eligible) and all(not item.missing_prices for item in self.eligible)

    def reservation_proposals(self):
        """Fail closed for the entire eligible batch if any price is unknown."""
        if not self.pricing_complete:
            raise UnknownPrice("A nonempty fully priced eligible batch is required.")
        return tuple((item.item.resource_id, item.reservation_amounts()) for item in self.eligible)


def _cost_range(rate, quantity):
    return CostRange(rate.cost(quantity.lower), rate.cost(quantity.upper))


def _maximum(value):
    value = value.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    if value >= Decimal(10**14):
        raise ValueError("The reservation maximum exceeds ledger precision.")
    return value


def _estimate_item(item, *, rates, model, at):
    workload = item.workload
    concepts = [PriceConcept.INPUT, PriceConcept.OUTPUT]
    if workload.ocr_mode == OCRMode.BILLABLE and workload.ocr_page_cap:
        concepts.append(PriceConcept.OCR)
    selected = {}
    missing = []
    for concept in concepts:
        try:
            price_model = workload.ocr_model if concept == PriceConcept.OCR else model
            selected[concept] = find_rate(rates, model=price_model, concept=concept, at=at)
        except UnknownPrice:
            missing.append(concept)
    if missing:
        return ItemEstimate(item, tuple(selected.values()), tuple(missing),
                            None, None, None, None, None, None, None)

    instructions = _cost_range(selected[PriceConcept.INPUT], workload.instructions.quantity)
    evidence = _cost_range(selected[PriceConcept.INPUT], workload.evidence.quantity)
    output = _cost_range(selected[PriceConcept.OUTPUT], workload.output)
    ocr = (CostRange(Decimal(0), Decimal(0)) if PriceConcept.OCR not in selected
           else _cost_range(selected[PriceConcept.OCR], workload.ocr_pages))
    components = (instructions, evidence, output, ocr)
    expected = CostRange(
        sum((cost.lower_usd for cost in components), Decimal(0)),
        sum((cost.upper_usd for cost in components), Decimal(0)),
    )
    multiplier = workload.max_calls * (1 + workload.margin_fraction)
    maximum_ai = _maximum(multiplier * (
        selected[PriceConcept.INPUT].cost(workload.input_token_cap)
        + selected[PriceConcept.OUTPUT].cost(workload.output_token_cap)
    ))
    maximum_ocr = _maximum(multiplier * selected[PriceConcept.OCR].cost(workload.ocr_page_cap)
                           if PriceConcept.OCR in selected else Decimal(0))
    return ItemEstimate(item, tuple(selected.values()), (), instructions, evidence,
                        output, ocr, expected, maximum_ai, maximum_ocr)


def estimate_batch(*, company_id, model, items, rates, at):
    """Price caller-prepared eligibility snapshots; perform no I/O or authorization.

    Dates, exact rates, count ranges, approximation methods, caps and margins are
    retained in the result. Amounts use Decimal USD; only per-item/concept reserve
    maxima round up to six decimals. No caching discount is assumed. The caller
    must enforce caps and revalidate evidence/permissions/prices before spending.
    """
    at = utc_instant(at)
    if type(company_id) is not int or company_id < 1 or not model.strip():
        raise ValueError("A persisted company identity and exact model are required.")
    items, rates = tuple(items), tuple(rates)
    identities = [item.resource_id for item in items]
    if len(set(identities)) != len(identities):
        raise ValueError("Each resource can occur only once in the initial batch.")
    with localcontext() as context:
        context.prec = 64
        pending = tuple(item for item in items if item.pending_reason is not None)
        eligible = tuple(_estimate_item(item, rates=rates, model=model, at=at)
                         for item in items if item.pending_reason is None)
        known = all(not item.missing_prices for item in eligible)
        cost = CostRange(
            sum((item.estimated_cost.lower_usd for item in eligible), Decimal(0)),
            sum((item.estimated_cost.upper_usd for item in eligible), Decimal(0)),
        ) if known else None
        maximum = sum((item.maximum_ai_usd + item.maximum_ocr_usd for item in eligible),
                      Decimal(0)) if known else None
    return BatchEstimate(company_id, model, at, eligible, pending, cost, maximum)
