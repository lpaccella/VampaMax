from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
import json
import unittest

from tools import check_stage1


class Stage1TariffTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(
            check_stage1.TARIFFS_PATH.read_text(encoding="utf-8"), parse_float=Decimal,
        )
        self.items = {item["id"]: item for item in self.catalog["partidas"]}
        self.references = {item["id"]: item for item in self.catalog["referencias"]}

    def test_valid_catalog_from_cli(self):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = check_stage1.main(["--tariffs"])
        self.assertEqual(status, 0, stderr.getvalue())
        self.assertIn("tarifas.json: catálogo válido", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_prices_are_traceable_to_provider_documentation(self):
        for item_id, amount, unit, url in (
            (
                "google-custom-search-adicional", 5, "1 000 consultas adicionales",
                "https://developers.google.com/custom-search/v1/overview#pricing",
            ),
            (
                "openai-gpt-6-luna-entrada", Decimal("0.10"),
                "1 000 000 de tokens de entrada sin caché",
                "https://developers.openai.com/api/docs/models/gpt-6-luna",
            ),
        ):
            with self.subTest(item_id=item_id):
                item = self.items[item_id]
                reference = self.references[item["referencia"]]
                self.assertEqual(item["tipo"], "precio por unidad")
                self.assertEqual(item["importe"], amount)
                self.assertEqual(item["moneda"], "USD")
                self.assertEqual(item["unidad"], unit)
                self.assertEqual(reference["tipo"], "documental")
                self.assertEqual(item["fecha"], reference["fecha"])
                self.assertEqual(reference["referencia"], url)

    def test_unknown_price_stays_pending(self):
        item = self.items["google-toda-la-web"]
        self.assertEqual(item["tipo"], "precio desconocido")
        self.assertEqual(item["estado"], "pendiente")
        self.assertTrue(item["importe"]["desconocido"].strip())
        self.assertTrue(item["impuestos"]["desconocido"].strip())
        self.assertTrue(item["motivo"].strip())

        item["estado"] = "documentado"
        with self.assertRaisesRegex(ValueError, r"\.estado: .*pendiente"):
            check_stage1.validate_tariff_catalog(self.catalog)

    def test_unknown_price_cannot_be_replaced_with_zero(self):
        self.items["google-toda-la-web"]["importe"] = 0
        with self.assertRaisesRegex(ValueError, r"\.importe: .*tipo de tarifa"):
            check_stage1.validate_tariff_catalog(self.catalog)

    def test_published_price_pending_authorization_requires_reason(self):
        del self.items["gitlab-premium"]["motivo"]
        with self.assertRaisesRegex(ValueError, r"\.motivo: campo obligatorio ausente"):
            check_stage1.validate_tariff_catalog(self.catalog)

    def test_included_quota_has_a_limit_and_no_additional_charge(self):
        item = self.items["google-custom-search-cuota"]
        self.assertEqual(item["tipo"], "cuota incluida")
        self.assertEqual(item["importe"], 0)
        self.assertEqual(item["cuota"], {"limite": 100, "unidad": "consultas", "periodo": "día"})
        item["importe"] = 5
        with self.assertRaisesRegex(ValueError, r"\.importe: .*cuota incluida"):
            check_stage1.validate_tariff_catalog(self.catalog)

    def test_requires_resolvable_documentary_reference(self):
        item = self.items["google-custom-search-adicional"]
        reference_id = item["referencia"]
        item["referencia"] = "sin-referencia"
        with self.assertRaisesRegex(ValueError, r"\.referencia: el ID indicado no existe"):
            check_stage1.validate_tariff_catalog(self.catalog)

        item["referencia"] = reference_id
        self.references[reference_id]["tipo"] = "simulada"
        with self.assertRaisesRegex(ValueError, r"\.tipo: .*documental"):
            check_stage1.validate_tariff_catalog(self.catalog)

    def test_requires_all_sources(self):
        self.catalog["partidas"].remove(self.items["wayback-cdx-publico"])
        with self.assertRaisesRegex(ValueError, "faltan fuentes: wayback"):
            check_stage1.validate_tariff_catalog(self.catalog)


if __name__ == "__main__":
    unittest.main()
