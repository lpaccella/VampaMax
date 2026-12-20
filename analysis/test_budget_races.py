from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from threading import Barrier, Event
from time import monotonic
from uuid import uuid4

import psycopg
from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from analysis.budget import ReservationStatus, reserve
from analysis.models import MonthlyBudget
from analysis.periods import open_period
from companies.models import Company


class ForcedRollback(RuntimeError):
    pass


class BudgetRaceTests(TransactionTestCase):
    def setUp(self):
        MonthlyBudget.objects.create(limit_usd=Decimal("10"))
        self.period = open_period(datetime(2026, 12, 18, tzinfo=UTC))
        self.company = Company.objects.create(name="Fictional Orchard")
        self.work_ids = [uuid4(), uuid4()]
        self.observer = psycopg.connect(
            **connection.get_connection_params(), autocommit=True
        )
        self.addCleanup(self.observer.close)
        self.observer.execute("SET statement_timeout = '2s'")
        self.observer_pid = self.observer.execute("SELECT pg_backend_pid()").fetchone()[0]

    def reserve_work(self, index):
        return reserve(
            period_id=self.period.pk, company_id=self.company.pk,
            work_id=self.work_ids[index], attempt_number=1,
            amounts_usd={"ai": Decimal("7")},
        )

    def participate(self, index, barrier, pids, action):
        # Django connections are thread-local; each participant owns its session.
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SET statement_timeout = '15s'")
                cursor.execute("SET idle_in_transaction_session_timeout = '20s'")
                cursor.execute("SELECT pg_backend_pid()")
                pids[index] = cursor.fetchone()[0]
            barrier.wait(timeout=5)
            return action(index), None
        except Exception as error:
            return None, error
        finally:
            connections.close_all()

    def wait_for_blockers(self, waiting_pids, blocker_pid):
        deadline = monotonic() + 5
        pause = Event()
        while monotonic() < deadline:
            blockers = [
                self.observer.execute("SELECT pg_blocking_pids(%s)", [pid]).fetchone()[0]
                for pid in waiting_pids
            ]
            # A second waiter can queue behind the first, which is itself blocked.
            if all(blockers) and any(blocker_pid in group for group in blockers):
                return
            pause.wait(timeout=0.01)
        raise AssertionError("Participants did not contend for the budget lock in time.")

    def collect(self, futures, pids):
        # Read both outcomes before asserting so one exception cannot hide another.
        outcomes = [future.result(timeout=20) for future in futures]
        self.assertNotIn(None, pids)
        self.assertEqual(len(set([*pids, self.observer_pid])), 3)
        return outcomes

    def observed_ledger(self):
        # A separate transaction sees only committed attempts and movements.
        with self.observer.transaction():
            attempts = self.observer.execute(
                "SELECT id, work_id, attempt_number, period_id, company_id "
                "FROM analysis_ledgerattempt ORDER BY id"
            ).fetchall()
            movements = self.observer.execute(
                "SELECT attempt_id, concept, kind, amount_usd "
                "FROM analysis_ledgermovement ORDER BY id"
            ).fetchall()
            limit = self.observer.execute(
                "SELECT limit_usd FROM analysis_budgetperiod WHERE id = %s",
                [self.period.pk],
            ).fetchone()[0]
        return attempts, movements, limit - sum((row[3] for row in movements), Decimal(0))

    def assert_committed_reservation(self, index, result):
        self.assertEqual(result.status, ReservationStatus.ADMITTED)
        self.assertEqual(result.available_usd, Decimal("3"))
        self.assertEqual(self.observed_ledger(), (
            [(result.attempt_id, self.work_ids[index], 1, self.period.pk, self.company.pk)],
            [(result.attempt_id, "ai", "reservation", Decimal("7"))],
            Decimal("3"),
        ))

    def test_two_seven_dollar_attempts_have_one_winner_with_ten_dollars(self):
        barrier = Barrier(3)
        pids = [None, None]
        coordination_error = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                # Hold the gate until both real sessions are waiting on the lock.
                with transaction.atomic():
                    MonthlyBudget.objects.select_for_update().get(scope="installation")
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        blocker_pid = cursor.fetchone()[0]
                    futures = [pool.submit(
                        self.participate, index, barrier, pids, self.reserve_work,
                    ) for index in range(2)]
                    barrier.wait(timeout=5)
                    self.wait_for_blockers(pids, blocker_pid)
            except Exception as error:
                coordination_error = error
            finally:
                barrier.abort()
            outcomes = self.collect(futures, pids)

        self.assertIsNone(coordination_error, repr(coordination_error))
        self.assertEqual([error for _, error in outcomes], [None, None])
        results = [result for result, _ in outcomes]
        self.assertCountEqual([result.status for result in results], [
            ReservationStatus.ADMITTED, ReservationStatus.PENDING,
        ])
        winner = next(i for i, result in enumerate(results)
                      if result.status == ReservationStatus.ADMITTED)
        pending = results[1 - winner]
        self.assertIsNone(pending.attempt_id)
        self.assertEqual(pending.available_usd, Decimal("3"))
        self.assert_committed_reservation(winner, results[winner])

    def test_waiting_competitor_can_reserve_after_outer_transaction_rolls_back(self):
        barrier = Barrier(3)
        reserved = Event()
        release = Event()
        pids = [None, None]
        coordination_error = None
        before_rollback = None

        def action(index):
            if index == 0:
                with transaction.atomic():
                    result = self.reserve_work(index)
                    if result.status != ReservationStatus.ADMITTED:
                        raise AssertionError("The first reservation must be admitted.")
                    reserved.set()
                    if not release.wait(timeout=10):
                        raise TimeoutError("Timed out waiting to roll back the reservation.")
                    raise ForcedRollback("Fictional failure before commit")
            if not reserved.wait(timeout=5):
                raise TimeoutError("The first participant did not reserve in time.")
            return self.reserve_work(index)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(
                self.participate, index, barrier, pids, action,
            ) for index in range(2)]
            try:
                barrier.wait(timeout=5)
                if not reserved.wait(timeout=5):
                    raise TimeoutError("The first participant did not reserve in time.")
                self.wait_for_blockers([pids[1]], pids[0])
                before_rollback = self.observed_ledger()
            except Exception as error:
                coordination_error = error
            finally:
                release.set()
                barrier.abort()
            outcomes = self.collect(futures, pids)

        self.assertIsNone(coordination_error, repr(coordination_error))
        self.assertEqual(before_rollback, ([], [], Decimal("10")))
        self.assertIsNone(outcomes[0][0])
        self.assertIsInstance(outcomes[0][1], ForcedRollback)
        self.assertEqual(str(outcomes[0][1]), "Fictional failure before commit")
        self.assertIsNone(outcomes[1][1], repr(outcomes[1][1]))
        self.assert_committed_reservation(1, outcomes[1][0])
