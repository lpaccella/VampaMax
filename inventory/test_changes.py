from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest import TestCase
from zoneinfo import ZoneInfo

from .changes import ChangeKind, ObservationSnapshot, compare_observations
from .connectors.contracts import NormalizedReference, StorageLocation


class ObservationComparisonTests(TestCase):
    observed_at = datetime(2027, 2, 1, 9, tzinfo=UTC)
    next_observed_at = datetime(2027, 2, 2, 9, tzinfo=UTC)
    published_at = datetime(2027, 1, 15, tzinfo=UTC)
    modified_at = datetime(2027, 1, 10, tzinfo=UTC)
    next_modified_at = datetime(2027, 1, 11, tzinfo=UTC)
    storage = StorageLocation(storage_type="aws", bucket="fixture", path="Guides/Contact.txt")
    reference = NormalizedReference(
        name=" Contact sheet ",
        storage=storage,
        size_bytes=100,
        published_at=published_at,
        modified_at=modified_at,
        url="https://example.test/Guides/Contact.txt",
        provider_id="00042",
        provider_bucket_id="00007",
        attribution_evidence=(" Contact team ",),
    )

    def setUp(self):
        self.previous = ObservationSnapshot(
            company_source_id=1, observed_at=self.observed_at, reference=self.reference
        )

    def next_observation(self, **reference_changes):
        return replace(
            self.previous,
            observed_at=self.next_observed_at,
            reference=replace(self.reference, **reference_changes),
        )

    def test_initial_observation_establishes_baseline(self):
        result = compare_observations(None, self.previous, baseline_established=False)
        self.assertEqual(result.kind, ChangeKind.BASELINE)
        self.assertIsNone(result.previous)
        self.assertIs(result.current, self.previous)

    def test_first_discovery_after_baseline_preserves_older_publication(self):
        current = self.next_observation(
            name="Visit sheet", storage=replace(self.storage, path="Guides/Visits.txt")
        )
        result = compare_observations(None, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.NEW)
        self.assertEqual(result.current.observed_at, self.next_observed_at)
        self.assertEqual(result.current.reference.published_at, self.published_at)

    def test_query_time_alone_is_a_repeat(self):
        result = compare_observations(
            self.previous, self.next_observation(), baseline_established=True
        )
        self.assertEqual(result.kind, ChangeKind.REPEAT)
        self.assertEqual(result.differing_fields, ())

    def test_joint_known_size_and_modification_change_preserves_both_observations(self):
        current = self.next_observation(size_bytes=120, modified_at=self.next_modified_at)
        result = compare_observations(self.previous, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.RELEVANT_CHANGE)
        self.assertEqual(result.differing_fields, ("size_bytes", "modified_at"))
        self.assertIs(result.previous, self.previous)
        self.assertIs(result.current, current)
        self.assertEqual(result.previous.reference, self.reference)
        self.assertEqual(
            result.current.reference,
            replace(self.reference, size_bytes=120, modified_at=self.next_modified_at),
        )

    def test_isolated_differences_are_insufficient(self):
        for field, value in (
            ("size_bytes", 120),
            ("modified_at", self.next_modified_at),
            ("published_at", None),
            ("provider_id", "00043"),
        ):
            with self.subTest(field=field):
                result = compare_observations(
                    self.previous, self.next_observation(**{field: value}), baseline_established=True
                )
                self.assertEqual(result.kind, ChangeKind.INSUFFICIENT_EVIDENCE)
                self.assertEqual(result.differing_fields, (field,))

    def test_unknown_values_cannot_support_a_joint_change(self):
        for field in ("size_bytes", "modified_at"):
            for unknown_side in ("previous", "current"):
                with self.subTest(field=field, unknown_side=unknown_side):
                    previous_reference = self.reference
                    current_values = {"size_bytes": 120, "modified_at": self.next_modified_at}
                    if unknown_side == "previous":
                        previous_reference = replace(previous_reference, **{field: None})
                    else:
                        current_values[field] = None
                    previous = replace(self.previous, reference=previous_reference)
                    result = compare_observations(
                        previous, self.next_observation(**current_values), baseline_established=True
                    )
                    self.assertEqual(result.kind, ChangeKind.INSUFFICIENT_EVIDENCE)

    def test_matching_unknowns_are_a_repeat(self):
        previous = replace(
            self.previous, reference=replace(self.reference, size_bytes=None, modified_at=None)
        )
        current = replace(previous, observed_at=self.next_observed_at)
        result = compare_observations(previous, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.REPEAT)

    def test_zero_bytes_is_known(self):
        current = self.next_observation(size_bytes=0, modified_at=self.next_modified_at)
        result = compare_observations(self.previous, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.RELEVANT_CHANGE)

    def test_equivalent_offsets_are_normalized_to_utc(self):
        offset = timezone(timedelta(hours=2))
        current = replace(
            self.next_observation(modified_at=self.modified_at.astimezone(offset)),
            observed_at=self.next_observed_at.astimezone(offset),
        )
        result = compare_observations(self.previous, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.REPEAT)
        self.assertIs(result.current.observed_at.tzinfo, UTC)
        self.assertIs(result.current.reference.modified_at.tzinfo, UTC)

    def test_distinct_instants_in_a_repeated_local_hour_are_comparable(self):
        paris = ZoneInfo("Europe/Paris")
        first = datetime(2026, 10, 25, 2, 30, tzinfo=paris, fold=0)
        second = first.replace(fold=1)
        previous = replace(self.previous, reference=replace(self.reference, modified_at=first))
        current = self.next_observation(size_bytes=120, modified_at=second)
        result = compare_observations(previous, current, baseline_established=True)
        self.assertEqual(result.kind, ChangeKind.RELEVANT_CHANGE)

    def test_naive_timestamps_are_rejected(self):
        naive = self.modified_at.replace(tzinfo=None)
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            replace(self.previous, observed_at=naive)
        for field in ("published_at", "modified_at", "captured_at"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "timezone-aware"):
                self.next_observation(**{field: naive})

    def test_different_company_sources_or_literal_paths_are_rejected(self):
        for current in (
            replace(self.previous, company_source_id=2),
            self.next_observation(storage=replace(self.storage, path="guides/Contact.txt")),
        ):
            with self.subTest(identity=current.identity):
                with self.assertRaisesRegex(ValueError, "same storage resource"):
                    compare_observations(self.previous, current, baseline_established=True)
