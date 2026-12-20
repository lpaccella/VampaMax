"""Explicit USD rate snapshots. No provider prices or live lookups are implicit."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from enum import StrEnum


class PriceConcept(StrEnum):
    INPUT = "input_tokens"
    OUTPUT = "output_tokens"
    OCR = "ocr_pages"


class UnknownPrice(ValueError):
    """Spending cannot be proposed without the required dated rate."""


def utc_instant(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware pricing instant is required.")
    return value.astimezone(UTC)


def nonnegative_decimal(value):
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("A finite nonnegative Decimal is required.")
    return value


@dataclass(frozen=True)
class Rate:
    model: str
    concept: PriceConcept
    # USD per million input/output tokens, or per OCR page.
    usd: Decimal
    effective_from: datetime
    effective_until: datetime
    reference: str

    def __post_init__(self):
        if not self.model.strip() or not self.reference.strip():
            raise ValueError("A model and rate reference are required.")
        object.__setattr__(self, "concept", PriceConcept(self.concept))
        object.__setattr__(self, "effective_from", utc_instant(self.effective_from))
        object.__setattr__(self, "effective_until", utc_instant(self.effective_until))
        if self.effective_from >= self.effective_until:
            raise ValueError("The rate validity interval must be nonempty.")
        nonnegative_decimal(self.usd)

    def cost(self, units):
        if type(units) is not int or units < 0:
            raise ValueError("A nonnegative integer quantity is required.")
        with localcontext() as context:
            context.prec = 64
            divisor = 1 if self.concept == PriceConcept.OCR else 1_000_000
            return self.usd * units / divisor


def find_rate(rates, *, model, concept, at):
    """Match one exact model/concept in a half-open validity interval."""
    at = utc_instant(at)
    concept = PriceConcept(concept)
    matches = [rate for rate in rates if rate.model == model and rate.concept == concept
               and rate.effective_from <= at < rate.effective_until]
    if len(matches) > 1:
        raise ValueError("Ambiguous rate snapshots for this model and concept.")
    if not matches:
        raise UnknownPrice("No applicable dated rate for a required concept.")
    return matches[0]


@dataclass(frozen=True)
class OCRUsage:
    """Fictional per-page billing evidence, independent of recognition quality."""

    model: str
    billed_pages: int | None = None
    outcome: str = "billed"


def price_ocr_usage(usage, *, rate, model, requested_pages):
    """Price known simulated usage with the attempt's frozen per-page rate."""
    if (type(requested_pages) is not int or requested_pages < 0
            or not isinstance(usage, OCRUsage) or usage.outcome != "billed" or usage.model != model
            or rate.model != model or rate.concept != PriceConcept.OCR
            or type(usage.billed_pages) is not int or not 0 <= usage.billed_pages <= requested_pages):
        raise ValueError("Matching bounded OCR usage and its approved per-page rate are required.")
    return rate.cost(usage.billed_pages)
