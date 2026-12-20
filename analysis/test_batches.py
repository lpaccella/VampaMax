from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import json
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import psycopg
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis.batches import (
    BatchConditions, BatchConflict, decide_batch, invalidate_batch, request_batch,
)
from analysis.estimates import EstimateItem, PendingReason, estimate_batch
from analysis.models import (
    BatchDecision, BatchMember, InitialBatch, LedgerAttempt, LedgerMovement,
)
from analysis.test_estimates import AT, MODEL, rate, workload
from analysis.pricing import PriceConcept
from companies.models import Company, CompanyQuery, CompanySource, Source
from content.models import ContentRequest, DownloadAttempt, PermissionEvent
from inventory.models import Observation, Provenance, Resource, SearchRun
from jobs.models import Job


MARKER = "Fictional transient document text and private marker"
CONDITIONS = BatchConditions("prompt-1", "schema-1", "input-policy-1")


class BatchFixtures:
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(name="Fictional Orchard")
        self.source, self.items = self.inventory(self.company, Source.GITHUB)
        self.estimate = self.price(self.items)

    def inventory(self, company, provider):
        source = company.sources.create(source=provider, enabled=True)
        query = source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="fictional")
        run = SearchRun.objects.create(company_source=source)
        run_query = run.queries.create(company_query=query, kind=query.kind,
                                       original_text="fictional", effective_query="fictional")
        items = []
        for index in range(3):
            resource = source.resources.create(
                storage_type="repository", bucket="fictional", path=f"record-{index}.pdf",
                first_detected_at=AT, last_observed_at=AT,
            )
            observation = resource.observations.create(
                search_run_query=run_query, observed_at=AT, name=MARKER,
            )
            provenance = Provenance.objects.create(
                observation=observation, url=f"https://fictional.example/{index}?token={MARKER}",
            )
            if index == 2:
                ContentRequest.objects.create(company=company, resource=resource,
                                              provenance=provenance, reason="Fictional review")
                items.append(EstimateItem(resource.pk, observation.pk,
                                          pending_reason=PendingReason.DOWNLOAD_PERMISSION))
            else:
                items.append(EstimateItem(resource.pk, observation.pk, workload()))
        return source, tuple(items)

    def price(self, items, company=None, rates=None):
        return estimate_batch(
            company_id=(company or self.company).pk, model=MODEL, items=items,
            rates=rates if rates is not None else (
                rate(PriceConcept.INPUT, "1000"), rate(PriceConcept.OUTPUT, "2000"),
            ), at=AT,
        )

    def request(self, **changes):
        terms = dict(company_source_id=self.source.pk, estimate=self.estimate,
                     conditions=CONDITIONS, request_id=uuid4())
        terms.update(changes)
        return request_batch(**terms)

    def decide(self, batch, action="accepted", **changes):
        terms = dict(batch_id=batch.pk, company_id=self.company.pk, action=action)
        terms.update(changes)
        return decide_batch(**terms)

    def invalidate(self, batch, reason="conditions_changed"):
        return invalidate_batch(batch_id=batch.pk, company_id=self.company.pk, reason=reason)

    def effects(self):
        return tuple(model.objects.count() for model in (
            Resource, Observation, LedgerAttempt, LedgerMovement, Job, ProcrastinateJob,
            PermissionEvent, DownloadAttempt,
        ))


class BatchTests(BatchFixtures, TestCase):
    def test_a04_rejection_preserves_three_references_and_has_no_spending_or_calls(self):
        before = self.effects()
        with (patch("httpx.Client.send") as synchronous,
              patch("httpx.AsyncClient.send") as asynchronous,
              patch("analysis.budget.reserve") as reserve):
            batch = self.request()
            result = self.decide(batch, "rejected")
            retry = self.decide(batch, "rejected")
            synchronous.assert_not_called()
            asynchronous.assert_not_called()
            reserve.assert_not_called()
        batch.refresh_from_db()
        self.assertEqual(batch.status, "rejected")
        self.assertTrue(result.created)
        self.assertFalse(retry.created)
        self.assertEqual(result.decision.pk, retry.decision.pk)
        self.assertEqual(batch.members.count(), 3)
        self.assertEqual(batch.members.filter(eligible=True).count(), 2)
        self.assertEqual(batch.members.get(eligible=False).pending_reason, "download_permission")
        self.assertEqual(self.source.resources.count(), 3)
        self.assertEqual(self.effects(), before)
        self.assertEqual(LedgerMovement.objects.count(), 0)
        self.assertEqual(ContentRequest.objects.get().status, "pending")

    def test_new_request_after_rejection_creates_pending_version_and_keeps_history(self):
        first = self.request()
        decision = self.decide(first, "rejected").decision
        second = self.request(previous_id=first.pk)
        self.assertEqual((second.previous_id, second.version, second.status), (first.pk, 2, "pending"))
        self.assertFalse(BatchDecision.objects.filter(batch=second).exists())
        self.assertEqual(second.members.count(), 3)
        self.assertEqual(InitialBatch.objects.get(pk=first.pk).status, "rejected")
        self.assertEqual(BatchDecision.objects.get(pk=decision.pk).action, "rejected")
        self.assertEqual(list(self.source.initial_batches.values_list("version", flat=True)), [1, 2])
        self.assertEqual(LedgerAttempt.objects.count(), 0)

    def test_acceptance_is_bound_to_exact_snapshot_and_repeated_delivery_posts_once(self):
        batch = self.request()
        snapshot, conditions = batch.estimate, batch.conditions
        first, second = self.decide(batch), self.decide(batch)
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(first.decision.pk, second.decision.pk)
        batch.refresh_from_db()
        self.assertEqual(batch.status, "accepted")
        self.assertEqual((batch.estimate, batch.conditions), (snapshot, conditions))
        self.assertEqual(first.decision.batch_id, batch.pk)
        self.assertEqual(first.decision.decided_at.utcoffset().total_seconds(), 0)
        self.assertEqual(BatchDecision.objects.count(), 1)
        self.assertEqual(LedgerMovement.objects.count(), 0)
        with self.assertRaises(BatchConflict):
            self.decide(batch, "rejected")

    def test_invalidated_acceptance_requires_a_new_acceptance_of_revised_conditions(self):
        first = self.request()
        original_decision = self.decide(first).decision
        self.invalidate(first)
        changed = replace(CONDITIONS, prompt_version="prompt-2")
        second = self.request(previous_id=first.pk, conditions=changed)
        with self.assertRaises(BatchConflict):
            self.decide(first)
        self.assertEqual(second.status, "pending")
        self.assertFalse(BatchDecision.objects.filter(batch=second).exists())
        decision = self.decide(second).decision
        self.assertNotEqual(decision.pk, original_decision.pk)
        first.refresh_from_db()
        self.assertEqual(first.status, "invalidated")
        self.assertEqual(first.decision.pk, original_decision.pk)
        self.assertEqual(first.conditions["prompt_version"], "prompt-1")
        self.assertEqual(second.conditions["prompt_version"], "prompt-2")

    def test_pending_invalidation_and_stale_rejection_cannot_decide_the_replacement(self):
        first = self.request()
        self.invalidate(first, "estimate_changed")
        changed = self.price(self.items, rates=(
            rate(PriceConcept.INPUT, "1500"), rate(PriceConcept.OUTPUT, "2000"),
        ))
        second = self.request(previous_id=first.pk, estimate=changed)
        self.assertNotEqual(first.estimate, second.estimate)
        for action in ("accepted", "rejected"):
            with self.subTest(action=action), self.assertRaises(BatchConflict):
                self.decide(first, action)
        self.assertEqual(second.status, "pending")

    def test_repeated_invalidation_keeps_first_reason_and_timestamp(self):
        batch = self.request()
        first = self.invalidate(batch, "permission_changed")
        second = self.invalidate(batch, "evidence_changed")
        self.assertEqual((first.invalidated_at, first.invalidation_reason),
                         (second.invalidated_at, second.invalidation_reason))
        self.assertEqual(second.invalidation_reason, "permission_changed")

    def test_unknown_prices_can_be_shown_or_rejected_but_cannot_be_accepted(self):
        batch = self.request(estimate=self.price(self.items, rates=()))
        self.assertFalse(batch.estimate["pricing_complete"])
        with self.assertRaises(BatchConflict):
            self.decide(batch)
        self.assertFalse(BatchDecision.objects.exists())
        self.decide(batch, "rejected")
        self.assertEqual(InitialBatch.objects.get(pk=batch.pk).status, "rejected")

    def test_snapshot_retains_rates_counts_caps_and_conditions_but_not_document_or_url(self):
        batch = self.request()
        batch.refresh_from_db()
        snapshot = batch.estimate
        self.assertEqual(snapshot["priced_at"], AT.isoformat())
        self.assertEqual(snapshot["eligible"][0]["rates"][0]["usd"], "1000")
        load = snapshot["eligible"][0]["item"]["workload"]
        self.assertEqual(load["instructions"]["quantity"], {"lower": 100, "upper": 100})
        self.assertEqual(load["evidence"]["method"], "declared_range")
        self.assertEqual((load["input_token_cap"], load["output_token_cap"]), (1500, 750))
        self.assertEqual(load["margin_fraction"], "0")
        self.assertEqual(batch.conditions, {"prompt_version": "prompt-1", "schema_version": "schema-1",
                                            "input_policy_version": "input-policy-1"})
        stored = json.dumps({"estimate": snapshot, "conditions": batch.conditions})
        self.assertNotIn(MARKER, stored)
        self.assertNotIn("https://", stored)
        self.assertNotIn("token=", stored)

    def test_request_uuid_is_idempotent_only_for_identical_terms(self):
        identity = uuid4()
        first = self.request(request_id=identity)
        second = self.request(request_id=identity)
        self.assertEqual(first.pk, second.pk)
        with self.assertRaises(BatchConflict):
            self.request(request_id=identity, conditions=replace(CONDITIONS, schema_version="schema-2"))
        self.assertEqual(InitialBatch.objects.count(), 1)
        self.assertEqual(BatchMember.objects.count(), 3)

    def test_pending_and_accepted_proposals_cannot_be_silently_replaced(self):
        batch = self.request()
        for accepted in (False, True):
            if accepted:
                self.decide(batch)
            with self.subTest(accepted=accepted), self.assertRaises(BatchConflict):
                self.request(previous_id=batch.pk)
        self.assertEqual(InitialBatch.objects.count(), 1)

    def test_new_source_has_separate_initial_batch_and_no_inherited_acceptance(self):
        first = self.request()
        self.decide(first)
        new_source, items = self.inventory(self.company, Source.GITLAB)
        batch = self.request(company_source_id=new_source.pk, estimate=self.price(items))
        self.assertEqual((batch.version, batch.previous_id, batch.status), (1, None, "pending"))
        self.assertEqual(batch.members.count(), 3)
        self.assertFalse(BatchDecision.objects.filter(batch=batch).exists())

    def test_foreign_company_source_resource_and_observation_are_rejected(self):
        other = Company.objects.create(name="Fictional Grove")
        foreign_source, foreign_items = self.inventory(other, Source.GITHUB)
        for estimate, source_id in (
            (self.estimate, foreign_source.pk),
            (self.price((foreign_items[0],)), self.source.pk),
            (self.price((replace(self.items[0], observation_id=self.items[1].observation_id),)), self.source.pk),
        ):
            with self.subTest(source_id=source_id), self.assertRaises((CompanySource.DoesNotExist, BatchConflict)):
                self.request(company_source_id=source_id, estimate=estimate)
        self.assertFalse(InitialBatch.objects.exists())
        batch = self.request()
        with self.assertRaises(InitialBatch.DoesNotExist):
            self.decide(batch, company_id=other.pk)
        with self.assertRaises(InitialBatch.DoesNotExist):
            invalidate_batch(batch_id=batch.pk, company_id=other.pk, reason="conditions_changed")

    def test_forged_estimate_totals_are_rejected(self):
        forged = replace(self.estimate, maximum_reservable_usd=Decimal(0))
        with self.assertRaises(BatchConflict):
            self.request(estimate=forged)
        self.assertFalse(InitialBatch.objects.exists())

    def test_regular_saves_cannot_overwrite_frozen_terms_members_or_decisions(self):
        batch = self.request()
        decision = self.decide(batch).decision
        for record in (batch, batch.members.first(), decision):
            with self.subTest(model=type(record)), self.assertRaises(ValidationError):
                record.save()

    def test_failure_after_members_are_written_rolls_back_the_whole_request(self):
        original = BatchMember.objects.bulk_create

        def fail(members):
            original(members)
            raise RuntimeError("Fictional failure after member insertion")

        with patch.object(BatchMember.objects, "bulk_create", side_effect=fail), self.assertRaises(RuntimeError):
            self.request()
        self.assertFalse(InitialBatch.objects.exists())
        self.assertFalse(BatchMember.objects.exists())

    def test_outer_rollback_removes_acceptance_and_allows_a_later_decision(self):
        batch = self.request()
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.decide(batch)
                raise RuntimeError("Fictional failure before commit")
        self.assertFalse(BatchDecision.objects.exists())
        self.assertTrue(self.decide(batch).created)

    def test_database_guards_single_decision_and_unique_member_per_version(self):
        batch = self.request()
        self.decide(batch)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BatchDecision.objects.create(batch=batch, action="rejected")
        self.invalidate(batch)
        replacement = self.request(previous_id=batch.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BatchDecision.objects.create(batch=replacement, action="unknown")
        member = batch.members.first()
        with self.assertRaises(IntegrityError), transaction.atomic():
            BatchMember.objects.create(batch=batch, resource=member.resource,
                                       observation=member.observation, position=99, eligible=True)


class ConcurrentBatchTests(BatchFixtures, TransactionTestCase):
    def setUp(self):
        super().setUp()
        # Django does not flush unmanaged Procrastinate tables between tests.
        baseline = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        self.addCleanup(self.clean_created_queue_rows, baseline)

    def clean_created_queue_rows(self, baseline):
        created = list(set(ProcrastinateJob.objects.values_list("pk", flat=True)) - baseline)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", [created])

    def race(self, actions):
        batch = self.request()
        barrier = Barrier(3)
        pids = [None, None]
        observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(observer.close)
        observer.execute("SET statement_timeout = '2s'")
        observer_pid = observer.execute("SELECT pg_backend_pid()").fetchone()[0]

        def participant(index):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SET statement_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids[index] = cursor.fetchone()[0]
                barrier.wait(timeout=5)
                return self.decide(batch, actions[index]), None
            except Exception as error:
                return None, error
            finally:
                connections.close_all()

        coordination_error = None
        futures = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                with transaction.atomic():
                    type(self.source).objects.select_for_update().get(pk=self.source.pk)
                    futures = [pool.submit(participant, index) for index in range(2)]
                    barrier.wait(timeout=5)
                    deadline = monotonic() + 5
                    while monotonic() < deadline:
                        if all(observer.execute("SELECT pg_blocking_pids(%s)", [pid]).fetchone()[0]
                               for pid in pids):
                            break
                        Event().wait(timeout=0.01)
                    else:
                        raise AssertionError("Both decisions must contend on the source lock.")
            except Exception as error:
                coordination_error = error
            finally:
                barrier.abort()
            outcomes = [future.result(timeout=20) for future in futures]
        self.assertIsNone(coordination_error, repr(coordination_error))
        self.assertEqual(len(set([*pids, observer_pid])), 3)
        with observer.transaction():
            decisions = observer.execute(
                "SELECT id, action FROM analysis_batchdecision WHERE batch_id = %s", [batch.pk],
            ).fetchall()
        self.assertEqual(len(decisions), 1)
        return batch, outcomes, decisions[0]

    def test_simultaneous_acceptance_creates_exactly_one_transition(self):
        batch, outcomes, observed = self.race(["accepted", "accepted"])
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertCountEqual([result.created for result, _ in outcomes], [True, False])
        self.assertEqual({result.decision.pk for result, _ in outcomes}, {observed[0]})
        self.assertEqual(observed[1], "accepted")
        self.assertEqual(BatchDecision.objects.get(batch=batch).pk, observed[0])

    def test_simultaneous_opposing_decisions_preserve_one_winner_and_one_conflict(self):
        _, outcomes, observed = self.race(["accepted", "rejected"])
        winners = [result for result, error in outcomes if error is None]
        errors = [error for _, error in outcomes if error is not None]
        self.assertEqual(len(winners), 1)
        self.assertTrue(winners[0].created)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], BatchConflict)
        self.assertEqual(winners[0].decision.action, observed[1])
