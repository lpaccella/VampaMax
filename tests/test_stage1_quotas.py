from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
from io import StringIO
import unittest

from tools import check_stage1


class Stage1QuotaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = check_stage1.read_json(check_stage1.SCENARIOS_PATH)
        cls.sources, cls.tariffs = check_stage1.read_quota_inputs()
        cls.reports = check_stage1.evaluate_scenarios(cls.record, cls.sources, cls.tariffs)
        cls.loads = {scenario["empresas"]: loads for scenario, _, loads in cls.reports}

    def comparison(self, companies, source, comparison_id):
        comparisons = self.loads[companies][source]["comparaciones"]
        return next(result for result in comparisons if result[0]["id"] == comparison_id)

    def test_calls_per_cycle_count_first_page_and_every_retry(self):
        actual = check_stage1.calls_per_cycle({
            "consultas": 2, "paginas_por_consulta": 3, "reintentos_por_pagina": 2,
        })
        self.assertEqual(actual, {"consultas": 2, "paginas": 6, "reintentos": 12, "llamadas": 18})

    def test_one_company_repository_case_matches_manual_calculation(self):
        load = self.loads[1]["github"]
        expected = {"inventario": 4, "seguimiento": 2}
        self.assertEqual({phase: row["llamadas"] for phase, row in load["ciclos"]["repositorios"].items()}, expected)
        _, quota, reference, peaks, status, _ = self.comparison(1, "github", "repositorios-minuto")
        self.assertEqual(peaks, {"minuto": 4})
        self.assertEqual(quota["limite"], 30)
        self.assertEqual(reference["tipo"], "documental")
        self.assertEqual(status, "suficiente")

    def test_calendar_month_recovers_anchor_after_february(self):
        start = datetime(2027, 1, 31, 9, tzinfo=timezone.utc)
        end = datetime(2027, 4, 30, 9, tzinfo=timezone.utc)
        dates = list(check_stage1.followup_dates(start, end, "1 mes"))
        self.assertEqual(dates, [
            datetime(2027, 2, 28, 9, tzinfo=timezone.utc),
            datetime(2027, 3, 31, 9, tzinfo=timezone.utc),
            datetime(2027, 4, 30, 9, tzinfo=timezone.utc),
        ])

    def test_exceeded_quota_uses_the_correct_operation_and_time_window(self):
        _, quota, _, peaks, status, reason = self.comparison(5, "github", "codigo-minuto")
        self.assertEqual(quota["limite"], 10)
        self.assertEqual(peaks, {"minuto": 5 * 3 * (1 + 1)})
        self.assertEqual(status, "excedida")
        self.assertEqual(reason, "exceso de 20")
        self.assertEqual(self.comparison(5, "github", "repositorios-minuto")[4], "suficiente")

    def test_daily_peak_combines_initial_and_same_day_followups(self):
        peaks = self.loads[20]["google"]["maximos"]
        self.assertEqual(peaks["dia"], {"inventario": 240, "seguimiento": 640, "total": 640})
        end_of_day = datetime(2026, 11, 30, 23, tzinfo=timezone.utc)
        records = deepcopy(self.record)
        records["ventana"]["hasta"] = end_of_day.date().isoformat()
        _, _, loads = check_stage1.evaluate_scenarios(records, self.sources, self.tariffs)[2]
        self.assertEqual(loads["google"]["maximos"]["dia"]["total"], 240 + 2 * 160)

    def test_monthly_peak_uses_calendar_month_and_credit_units(self):
        _, quota, _, peaks, status, _ = self.comparison(20, "shodan", "membership-creditos-mes")
        self.assertEqual(quota["unidad"], "créditos de consulta")
        self.assertEqual(peaks, {"mes": 31 * 4 * 20 * 2})
        self.assertEqual(status, "excedida")

    def test_unknown_quota_retains_reason_and_known_demand_windows(self):
        _, quota, _, peaks, status, reason = self.comparison(20, "urlscan", "cuenta-busqueda")
        self.assertEqual(peaks, {"minuto": 160, "hora": 160, "día": 320})
        self.assertEqual(reason, quota["limite"]["desconocido"])
        self.assertEqual(status, "desconocida")
        self.assertEqual(self.comparison(20, "wayback", "cdx-peticiones")[3:5], ({}, "desconocida"))

    def test_results_per_query_are_independent_of_requests_and_retries(self):
        _, quota, _, peaks, status, _ = self.comparison(20, "grayhatwarfare", "registered-resultados-busqueda")
        self.assertEqual(quota["limite"], 2000)
        self.assertEqual(peaks, {"por búsqueda o listado de archivos de un bucket": 3 * 100})
        self.assertEqual(status, "suficiente")

    def test_saved_peaks_are_checked_against_recalculation(self):
        records = deepcopy(self.record)
        records["escenarios"][0]["maximos"]["google"]["dia"]["total"] = 0
        reports = check_stage1.evaluate_scenarios(records, self.sources, self.tariffs)
        with self.assertRaisesRegex(ValueError, r"escenarios\[0\]\.maximos"):
            check_stage1.validate_scenario_maxima(reports)

    def test_cli_lists_scenarios_owner_hypotheses_and_quota_outcomes(self):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = check_stage1.main(["--quotas"])
        self.assertEqual(status, 0, stderr.getvalue())
        for text in (
            "Demanda simulada", "Hipótesis que debe validar el propietario",
            "1 empresa · cada 1 mes", "5 empresas · cada 24 horas", "20 empresas · cada 6 horas",
            "cuota suficiente", "cuota excedida", "cuota desconocida",
            "por el lote simultáneo de 5 empresas",
        ):
            self.assertIn(text, stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
