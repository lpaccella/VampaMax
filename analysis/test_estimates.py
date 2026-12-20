from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext

from django.test import SimpleTestCase

from analysis.estimates import (
    CostRange, EstimateItem, OCRMode, PendingReason, QuantityRange, TokenEstimate,
    TokenMethod, Workload, approximate_tokens, estimate_batch,
)
from analysis.pricing import PriceConcept, Rate, UnknownPrice, find_rate


AT = datetime(2026, 12, 18, tzinfo=UTC)
UNTIL = datetime(2027, 1, 1, tzinfo=UTC)
MODEL = "Fictional analysis model"
OCR_MODEL = "Fictional OCR model"


def tokens(lower, upper):
    return TokenEstimate(QuantityRange(lower, upper), TokenMethod.DECLARED)


def rate(price_concept, amount, **changes):
    return replace(Rate(
        model=OCR_MODEL if price_concept == PriceConcept.OCR else MODEL,
        concept=price_concept, usd=Decimal(amount), effective_from=AT,
        effective_until=UNTIL, reference="Fictional A05 USD rate sheet, 2026-12-18",
    ), **changes)


def workload(**changes):
    return replace(Workload(
        instructions=tokens(100, 100), evidence=tokens(900, 1400),
        output=QuantityRange(250, 750), input_token_cap=1500, output_token_cap=750,
        ocr_mode=OCRMode.NONE, ocr_pages=QuantityRange(0, 0), ocr_page_cap=0,
        max_calls=1, margin_fraction=Decimal(0),
    ), **changes)


class EstimateTests(SimpleTestCase):
    # SimpleTestCase prohibits database access: estimation cannot create periods,
    # reservations, content permission effects or queue entries.
    def setUp(self):
        self.rates = (
            rate(PriceConcept.INPUT, "1000"),
            rate(PriceConcept.OUTPUT, "2000"),
            rate(PriceConcept.OCR, "1"),
        )
        self.items = (
            EstimateItem(1, 11, workload()),
            EstimateItem(2, 22, workload(
                output=QuantityRange(250, 250), output_token_cap=250,
                ocr_mode=OCRMode.BILLABLE, ocr_pages=QuantityRange(1, 1),
                ocr_page_cap=1, ocr_model=OCR_MODEL,
            )),
            EstimateItem(3, 33, pending_reason=PendingReason.DOWNLOAD_PERMISSION),
        )

    def estimate(self, **changes):
        terms = dict(company_id=1, model=MODEL, items=self.items, rates=self.rates, at=AT)
        terms.update(changes)
        return estimate_batch(**terms)

    def test_a05_two_eligible_items_cost_four_to_six_and_third_stays_pending(self):
        result = self.estimate()
        self.assertEqual(result.estimated_cost, CostRange(Decimal(4), Decimal(6)))
        self.assertEqual(result.maximum_reservable_usd, Decimal(6))
        self.assertTrue(result.pricing_complete)
        self.assertEqual([entry.item.resource_id for entry in result.eligible], [1, 2])
        self.assertEqual(result.pending, (self.items[2],))
        self.assertEqual(result.reservation_proposals(), (
            (1, {"ai": Decimal(3), "ocr": Decimal(0)}),
            (2, {"ai": Decimal(2), "ocr": Decimal(1)}),
        ))
        for entry in result.eligible:
            self.assertEqual(entry.instruction_cost, CostRange(Decimal("0.1"), Decimal("0.1")))
            self.assertEqual(entry.evidence_cost, CostRange(Decimal("0.9"), Decimal("1.4")))
        self.assertEqual(result.eligible[0].output_cost, CostRange(Decimal("0.5"), Decimal("1.5")))
        self.assertEqual(result.eligible[1].ocr_cost, CostRange(Decimal(1), Decimal(1)))
        # Aggregate input counts include instructions: 2,000–3,000; output 500–1,000.
        loads = [entry.item.workload for entry in result.eligible]
        self.assertEqual(sum(w.instructions.quantity.lower + w.evidence.quantity.lower for w in loads), 2000)
        self.assertEqual(sum(w.instructions.quantity.upper + w.evidence.quantity.upper for w in loads), 3000)
        self.assertEqual((sum(w.output.lower for w in loads), sum(w.output.upper for w in loads)), (500, 1000))

    def test_local_ocr_is_zero_without_a_billable_rate(self):
        local = replace(self.items[1], workload=replace(
            self.items[1].workload, ocr_mode=OCRMode.LOCAL, ocr_model=None,
        ))
        result = self.estimate(items=(local,), rates=self.rates[:2])
        self.assertTrue(result.pricing_complete)
        self.assertEqual(result.estimated_cost, CostRange(Decimal("1.5"), Decimal(2)))
        self.assertEqual(result.eligible[0].ocr_cost, CostRange(Decimal(0), Decimal(0)))
        self.assertEqual(result.eligible[0].maximum_ocr_usd, 0)
        self.assertEqual(result.eligible[0].item.workload.ocr_pages, QuantityRange(1, 1))

    def test_billable_ocr_uses_its_own_model_rate_and_full_page_cap(self):
        item = replace(self.items[1], workload=replace(
            self.items[1].workload, ocr_page_cap=3, margin_fraction=Decimal("0.1"),
        ))
        result = self.estimate(items=(item,)).eligible[0]
        self.assertEqual(result.ocr_cost, CostRange(Decimal(1), Decimal(1)))
        self.assertEqual(result.maximum_ocr_usd, Decimal("3.3"))
        self.assertEqual(result.maximum_ai_usd, Decimal("2.2"))
        self.assertEqual(result.rates[-1].model, OCR_MODEL)

    def test_unknown_ai_or_ocr_rate_blocks_all_reservation_proposals(self):
        for missing in PriceConcept:
            with self.subTest(missing=missing):
                rates = tuple(r for r in self.rates if r.concept != missing)
                result = self.estimate(rates=rates)
                self.assertFalse(result.pricing_complete)
                self.assertIsNone(result.estimated_cost)
                self.assertIsNone(result.maximum_reservable_usd)
                blocked = next(entry for entry in result.eligible if entry.missing_prices)
                self.assertIn(missing, blocked.missing_prices)
                with self.assertRaises(UnknownPrice):
                    result.reservation_proposals()
                with self.assertRaises(UnknownPrice):
                    blocked.reservation_amounts()
        result = self.estimate(model="Unknown model")
        self.assertFalse(result.pricing_complete)
        self.assertEqual(result.eligible[0].missing_prices,
                         (PriceConcept.INPUT, PriceConcept.OUTPUT))

    def test_expected_cost_and_reservable_maximum_are_separate(self):
        item = replace(self.items[0], workload=workload(
            input_token_cap=2000, output_token_cap=1000,
            max_calls=2, margin_fraction=Decimal("0.25"),
        ))
        result = self.estimate(items=(item,))
        self.assertEqual(result.estimated_cost, CostRange(Decimal("1.5"), Decimal(3)))
        self.assertEqual(result.maximum_reservable_usd, Decimal(10))
        self.assertEqual(result.eligible[0].item.workload.max_calls, 2)

    def test_reservation_rounds_up_per_item_and_concept(self):
        tiny = replace(self.items[1], workload=workload(
            instructions=tokens(0, 0), evidence=tokens(1, 1),
            output=QuantityRange(0, 0), input_token_cap=1, output_token_cap=0,
            ocr_mode=OCRMode.BILLABLE, ocr_model=OCR_MODEL,
            ocr_pages=QuantityRange(1, 1), ocr_page_cap=1,
        ))
        rates = (rate(PriceConcept.INPUT, "0.1"), rate(PriceConcept.OUTPUT, "0"),
                 rate(PriceConcept.OCR, "0.0000001"))
        result = self.estimate(items=(tiny, replace(tiny, resource_id=4, observation_id=44)), rates=rates)
        self.assertEqual(result.estimated_cost, CostRange(Decimal("0.0000004"), Decimal("0.0000004")))
        self.assertEqual(result.maximum_reservable_usd, Decimal("0.000004"))
        for entry in result.eligible:
            self.assertEqual(entry.reservation_amounts(),
                             {"ai": Decimal("0.000001"), "ocr": Decimal("0.000001")})

    def test_snapshot_is_reproducible_across_decimal_context_and_input_mutation(self):
        items, rates = list(self.items), list(self.rates)
        first = self.estimate(items=items, rates=rates)
        with localcontext() as context:
            context.prec = 3
            second = self.estimate(items=iter(items), rates=iter(rates))
        self.assertEqual(first, second)
        items.clear()
        rates.clear()
        self.assertEqual(first, second)
        self.assertEqual(first.priced_at, AT)
        self.assertEqual(first.eligible[1].rates, self.rates)
        self.assertEqual(first.eligible[0].item.observation_id, 11)

    def test_utf8_approximation_is_declared_and_retains_counts_only(self):
        marker = "Fictional transient text: á🙂"
        value = approximate_tokens(marker)
        count = (len(marker.encode("utf-8")) + 3) // 4
        self.assertEqual(value, TokenEstimate(QuantityRange(count, count), TokenMethod.UTF8_APPROXIMATION))
        self.assertNotIn(marker, repr(value))
        self.assertEqual(approximate_tokens("").quantity, QuantityRange(0, 0))
        item = replace(self.items[0], workload=workload(evidence=value))
        result = self.estimate(items=(item,))
        self.assertNotIn(marker, repr(asdict(result)))
        self.assertEqual(result.eligible[0].item.workload.evidence.method, TokenMethod.UTF8_APPROXIMATION)

    def test_pending_reasons_are_explicit_and_never_charged(self):
        items = tuple(EstimateItem(i, i * 10, pending_reason=reason)
                      for i, reason in enumerate(PendingReason, 1))
        result = self.estimate(items=items, rates=())
        self.assertEqual(result.pending, items)
        self.assertEqual(result.eligible, ())
        self.assertEqual(result.maximum_reservable_usd, 0)
        self.assertFalse(result.pricing_complete)
        with self.assertRaises(UnknownPrice):
            result.reservation_proposals()
        empty = self.estimate(items=(), rates=())
        self.assertFalse(empty.pricing_complete)

    def test_invalid_ranges_caps_modes_and_margins_are_rejected(self):
        for bounds in ((-1, 1), (2, 1), (False, 1), (0, Decimal(1))):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                QuantityRange(*bounds)
        for change in (
            {"input_token_cap": 1499}, {"output_token_cap": 749}, {"max_calls": 0},
            {"max_calls": True}, {"ocr_page_cap": 1}, {"ocr_page_cap": -1},
            {"margin_fraction": Decimal("-0.1")}, {"margin_fraction": Decimal("NaN")},
            {"margin_fraction": Decimal("Infinity")}, {"margin_fraction": 0.1},
            {"ocr_mode": "unknown"}, {"ocr_mode": OCRMode.BILLABLE},
            {"ocr_model": OCR_MODEL},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                workload(**change)
        with self.assertRaises(ValueError):
            replace(self.items[1].workload, ocr_page_cap=0)

    def test_ambiguous_identity_and_eligibility_are_rejected(self):
        for item_args in (
            dict(resource_id=1, observation_id=11),
            dict(resource_id=0, observation_id=11, workload=workload()),
            dict(resource_id=1, observation_id=11, workload=workload(),
                 pending_reason=PendingReason.AI_PERMISSION),
        ):
            with self.subTest(item_args=item_args), self.assertRaises(ValueError):
                EstimateItem(**item_args)
        with self.assertRaises(ValueError):
            self.estimate(items=(self.items[0], replace(self.items[0], observation_id=12)))

    def test_maximum_outside_ledger_precision_is_rejected(self):
        with self.assertRaises(ValueError):
            self.estimate(rates=(rate(PriceConcept.INPUT, "1000000000000000000"), *self.rates[1:]))


class PricingTests(SimpleTestCase):
    def test_rates_are_dated_half_open_and_use_exact_model_and_concept(self):
        old = rate(PriceConcept.INPUT, "1000")
        new = rate(PriceConcept.INPUT, "1500", effective_from=UNTIL,
                   effective_until=UNTIL + timedelta(days=31))
        rates = (old, new)
        self.assertEqual(find_rate(rates, model=MODEL, concept=PriceConcept.INPUT, at=AT), old)
        self.assertEqual(find_rate(rates, model=MODEL, concept=PriceConcept.INPUT, at=UNTIL), new)
        for at, model, concept in (
            (AT - timedelta(microseconds=1), MODEL, PriceConcept.INPUT),
            (new.effective_until, MODEL, PriceConcept.INPUT),
            (AT, "Another model", PriceConcept.INPUT),
            (AT, MODEL, PriceConcept.OUTPUT),
        ):
            with self.subTest(at=at, model=model, concept=concept), self.assertRaises(UnknownPrice):
                find_rate(rates, model=model, concept=concept, at=at)

    def test_zero_rate_is_known_and_overlapping_rates_are_ambiguous(self):
        zero = rate(PriceConcept.INPUT, "0")
        self.assertEqual(find_rate((zero,), model=MODEL, concept=PriceConcept.INPUT, at=AT).cost(10), 0)
        with self.assertRaises(ValueError):
            find_rate((zero, zero), model=MODEL, concept=PriceConcept.INPUT, at=AT)

    def test_utc_normalization_and_invalid_pricing_inputs(self):
        offset = AT.astimezone(timezone(timedelta(hours=2)))
        self.assertEqual(rate(PriceConcept.INPUT, "1000", effective_from=offset).effective_from, AT)
        for change in (
            {"effective_from": AT.replace(tzinfo=None)}, {"effective_until": AT},
            {"usd": Decimal("-1")}, {"usd": Decimal("NaN")},
            {"usd": Decimal("Infinity")}, {"usd": 1}, {"model": ""},
            {"reference": ""}, {"concept": "unknown"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                rate(PriceConcept.INPUT, "1000", **change)
        with self.assertRaises(ValueError):
            find_rate((), model=MODEL, concept=PriceConcept.INPUT, at=AT.replace(tzinfo=None))
