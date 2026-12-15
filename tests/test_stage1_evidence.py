from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from tools import check_stage1


def example_source():
    return {
        "fuente": "github",
        "fecha": "2026-01-15",
        "estado": "probado",
        "motivo": "La lectura prevista devolvió la muestra del repositorio de prueba.",
        "plan": "Plan ficticio de lectura",
        "acceso": {
            "estado": "probado",
            "detalle": "Lectura de búsqueda con la cuenta ficticia.",
            "evidencia": ["lectura-1"],
        },
        "resultado_esperado": [
            {"muestra": "archivo-1", "descripcion": "Archivo del repositorio de prueba."},
        ],
        "cobertura": {
            "estado": "probado",
            "detalle": "Se recuperó el archivo en el ámbito del repositorio de prueba.",
            "documentada": "La búsqueda del plan de prueba cubre el repositorio.",
            "observada": [
                {
                    "muestra": "archivo-1",
                    "consulta": "muestra ficticia",
                    "resultado": "encontrado",
                    "detalle": "Se devolvió el archivo del repositorio de prueba.",
                    "referencia_resultado": "https://example.test/repositorio/archivo.txt",
                    "evidencia": "lectura-1",
                },
            ],
        },
        "paginacion": {"desconocido": "La muestra no permitió observar la segunda página."},
        "cuotas": [
            {
                "limite": 20,
                "unidad": "consultas",
                "periodo": "día",
                "ambito": "plan ficticio",
                "referencia": "manual-1",
            },
        ],
        "condiciones": "Lectura de la muestra ficticia.",
        "tarifa": [
            {
                "importe": 0.25,
                "moneda": "EUR",
                "impuestos": {"desconocido": "El manual ficticio no indica impuestos."},
                "unidad": "consulta",
                "fecha": "2026-01-15",
                "referencia": "manual-1",
            },
        ],
        "referencias": [
            {
                "id": "lectura-1",
                "tipo": "en vivo",
                "fecha": "2026-01-15",
                "referencia": "https://example.test/evidencia/lectura-1",
                "resumen": "Registro ficticio que representa una lectura en vivo.",
            },
            {
                "id": "manual-1",
                "tipo": "documental",
                "fecha": "2026-01-15",
                "referencia": "https://example.test/manual",
                "resumen": "Manual ficticio del plan que incluye tarifas y cuotas.",
            },
        ],
    }


class Stage1EvidenceTests(unittest.TestCase):
    def run_source(self, record, source="github"):
        stdout = StringIO()
        stderr = StringIO()
        with (
            patch.object(
                check_stage1.Path, "read_text", autospec=True, return_value=json.dumps(record),
            ) as read,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            status = check_stage1.main(["--source", source])
        read.assert_called_once_with(check_stage1.SOURCE_DIR / f"{source}.json", encoding="utf-8")
        return status, stdout.getvalue(), stderr.getvalue()

    def test_accepts_valid_source(self):
        status, stdout, stderr = self.run_source(example_source())
        self.assertEqual(status, 0)
        self.assertIn("github.json: ficha válida", stdout)
        self.assertEqual(stderr, "")

    def test_reports_missing_required_field(self):
        record = example_source()
        del record["plan"]
        status, stdout, stderr = self.run_source(record)
        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertIn("ficha.plan: campo obligatorio ausente", stderr)

    def test_accepts_pending_coverage_with_successful_access(self):
        record = example_source()
        record["estado"] = "pendiente"
        record["motivo"] = "Queda por ejecutar la búsqueda de la muestra."
        record["acceso"]["detalle"] = "Lectura de comprobación de acceso con la cuenta ficticia."
        record["cobertura"].update(
            estado="pendiente", detalle="Todavía no se buscó la muestra.", observada=[],
        )
        record["referencias"][0]["resumen"] = "Comprobación ficticia de acceso."
        status, stdout, stderr = self.run_source(record)
        self.assertEqual(status, 0)
        self.assertIn("acceso: probado, cobertura: pendiente, estado: pendiente", stdout)
        self.assertEqual(stderr, "")

    def test_rejects_proven_coverage_without_live_evidence_of_the_sample(self):
        for evidence_type in ("documental", "simulada"):
            with self.subTest(evidence_type=evidence_type):
                record = example_source()
                record["referencias"].append({
                    "id": "referencia-sin-lectura",
                    "tipo": evidence_type,
                    "fecha": "2026-01-15",
                    "referencia": "https://example.test/evidencia/muestra",
                    "resumen": "Registro sin una lectura en vivo de la muestra.",
                })
                record["cobertura"]["observada"][0]["evidencia"] = "referencia-sin-lectura"
                status, _, stderr = self.run_source(record)
                self.assertEqual(status, 1)
                self.assertIn("cobertura.observada", stderr)
                self.assertIn("resultado encontrado en vivo", stderr)
                self.assertIn("archivo-1", stderr)

    def test_requires_live_confirmation_for_each_expected_sample(self):
        record = example_source()
        record["resultado_esperado"].append(
            {"muestra": "archivo-2", "descripcion": "Un segundo archivo de prueba."},
        )
        status, _, stderr = self.run_source(record)
        self.assertEqual(status, 1)
        self.assertIn("resultado encontrado en vivo", stderr)
        self.assertIn("archivo-2", stderr)

    def test_rejects_overall_proven_with_pending_coverage(self):
        record = example_source()
        record["cobertura"].update(
            estado="pendiente", detalle="La consulta está pendiente.", observada=[],
        )
        status, _, stderr = self.run_source(record)
        self.assertEqual(status, 1)
        self.assertIn("cobertura.estado", stderr)

    def test_rejects_live_empty_result_as_proven_coverage(self):
        record = example_source()
        observation = record["cobertura"]["observada"][0]
        observation.update(resultado="vacío", detalle="La lectura devolvió cero resultados.")
        del observation["referencia_resultado"]
        status, _, stderr = self.run_source(record)
        self.assertEqual(status, 1)
        self.assertIn("resultado encontrado en vivo", stderr)

    def test_rejects_unknown_value_without_a_reason(self):
        record = example_source()
        record["paginacion"] = {"desconocido": "  "}
        status, _, stderr = self.run_source(record)
        self.assertEqual(status, 1)
        self.assertIn("paginacion.desconocido", stderr)

    def test_template_can_start_a_pending_file(self):
        template = check_stage1.SOURCE_DIR / "plantilla.json"
        record = json.loads(template.read_text(encoding="utf-8"))
        record.update(fuente="wayback", fecha="2026-01-15")
        status, stdout, stderr = self.run_source(record, source="wayback")
        self.assertEqual(status, 0)
        self.assertIn("wayback.json: ficha válida", stdout)
        self.assertEqual(stderr, "")
