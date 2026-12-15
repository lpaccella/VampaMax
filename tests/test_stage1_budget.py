from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
import unittest
from unittest.mock import Mock, patch

from tools import check_stage1


class Stage1BudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, catalog = check_stage1.read_quota_inputs()
        cls.tariffs = {item["id"]: item for item in catalog["partidas"]}
        cls.report = check_stage1.build_budget_report()

    def test_token_rate_is_per_million(self):
        input_tariff = self.tariffs["openai-gpt-6-luna-entrada"]
        output_tariff = self.tariffs["openai-gpt-6-luna-salida"]
        self.assertEqual(check_stage1.tariff_cost(input_tariff, 125_000, 1_000_000), Decimal("0.0125"))
        self.assertEqual(check_stage1.tariff_cost(output_tariff, 40_000, 1_000_000), Decimal("0.02"))

    def test_one_company_totals_match_manual_calculation(self):
        fixed = Decimal(24 + 5)
        initial_low = (Decimal("0.0032") + Decimal("0.0028")).normalize()
        initial_high = Decimal("0.0054") + Decimal("0.0054")
        monthly_low = Decimal("0.0002") + Decimal("0.000175")
        monthly_high = Decimal("0.0006") + Decimal("0.0006")
        first = self.report.split("## 1 empresa", 1)[1].split("## 5 empresas", 1)[0]
        self.assertIn(f"| Arranque sin análisis inicial | 0 USD | 0 EUR · {fixed} USD |", first)
        self.assertIn(
            f"| Arranque si se acepta el análisis inicial | {initial_low} a {initial_high} USD | "
            f"0 EUR · {fixed + initial_low} a {fixed + initial_high} USD |",
            first,
        )
        self.assertIn(
            "| Seguimiento mensual con análisis elegible | 0.000375 a 0.0012 USD | "
            f"0 EUR · {fixed + monthly_low} a {fixed + monthly_high} USD |",
            first,
        )

    def test_paid_source_plans_are_optional_and_free_coverage_stays_scoped(self):
        fixed = self.report.split("## Costos fijos de referencia", 1)[1].split("##", 1)[0]
        optional = self.report.split("## Planes de pago opcionales", 1)[1].split("##", 1)[0]
        self.assertIn("| Fuentes · GitLab.com Free | 1 | 0 USD |", fixed)
        self.assertNotIn("Premium", fixed)
        self.assertNotIn("Shodan", fixed)
        self.assertIn("GitLab Premium | usuario al mes | 29 USD", optional)
        self.assertIn("GrayHatWarfare · Premium | mes de suscripción | 25 EUR", optional)
        self.assertIn("348 USD por usuario y año", optional)
        self.assertIn("En GitLab Free la búsqueda básica de código se limita al proyecto", self.report)
        self.assertIn("El alcance gratuito para esta carga queda pendiente", self.report)

    def test_unknown_price_and_currency_remain_visible_and_outside_subtotals(self):
        google = check_stage1.BudgetLine("Google", self.tariffs["google-toda-la-web"])
        shodan = check_stage1.BudgetLine("Shodan", self.tariffs["shodan-membership"])
        for line in (google, shodan):
            self.assertEqual(line.costs(), (None, None))
        self.assertEqual(check_stage1.known_subtotals([google, shodan]), {})
        self.assertIn("Google · Solución de búsqueda de toda la web | Pendiente.", self.report)
        self.assertIn("Falta una oferta oficial aplicable", self.report)
        self.assertIn(
            "Shodan · Membership | pago único | Pendiente. Importe publicado 49.",
            self.report,
        )

    def test_subtotals_keep_nonzero_currencies_separate(self):
        lines = [
            check_stage1.BudgetLine("Servidor", self.tariffs["infra-digitalocean-basic"]),
            check_stage1.BudgetLine("Alternativa", self.tariffs["grayhatwarfare-premium"]),
        ]
        self.assertEqual(
            check_stage1.known_subtotals(lines),
            {"USD": (Decimal(24), Decimal(24)), "EUR": (Decimal(25), Decimal(25))},
        )

    def test_google_legacy_applies_daily_quota_and_ignores_dates_after_sunset(self):
        dates = {date(2026, 12, 30): 50, date(2026, 12, 31): 240, date(2027, 1, 1): 1_000}
        google = check_stage1.google_legacy_line(dates, self.tariffs)
        self.assertEqual(google.quantity, 140)
        self.assertEqual(google.costs(), (Decimal("0.70"), Decimal("0.70")))
        self.assertIn("16740 consultas excedentes. 83.7 USD adicionales", self.report)

    def test_transfer_is_charged_above_each_included_quota(self):
        lines = check_stage1.operating_budget(2_100, "seguimiento", self.tariffs)
        by_id = {line.tariff["id"]: line for line in lines}
        droplet = by_id["transferencia-digitalocean-droplet-exceso"]
        spaces = by_id["transferencia-digitalocean-spaces-exceso"]
        self.assertEqual((droplet.quantity, droplet.costs()[0]), (200, Decimal("2.00")))
        self.assertEqual((spaces.quantity, spaces.costs()[0]), (26, Decimal("0.26")))
        self.assertEqual(by_id["copias-digitalocean-spaces-exceso"].costs()[0], Decimal("205.00"))

    def test_cli_audits_saved_budget_and_prints_all_three_scenarios(self):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = check_stage1.main(["--budget"])
        self.assertEqual(status, 0, stderr.getvalue())
        output = stdout.getvalue()
        self.assertEqual(output, self.report)
        for title in ("## 1 empresa", "## 5 empresas", "## 20 empresas"):
            self.assertIn(title, output)

    def test_cli_rejects_stale_budget(self):
        stale = Mock(name="budget_path")
        stale.name = "presupuesto.md"
        stale.read_text.return_value = self.report.replace("29 USD", "0 USD", 1)
        stderr = StringIO()
        with patch.object(check_stage1, "BUDGET_PATH", stale), redirect_stderr(stderr):
            status = check_stage1.main(["--budget"])
        self.assertEqual(status, 1)
        self.assertIn("presupuesto.md: el informe guardado difiere", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
