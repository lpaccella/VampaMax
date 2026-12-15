from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tools import check_stage1


def table(columns, rows):
    return "\n".join(
        "| " + " | ".join(row) + " |" for row in (columns, ("---",) * len(columns), *rows)
    ) + "\n"


class Stage1CloseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.folder = self.root / "docs" / "etapa-1"
        (self.folder / "fuentes").mkdir(parents=True)
        stage0 = self.folder.parent / "etapa-0"
        stage0.mkdir()
        for name in ("alcance.md", "decisiones.md", "pruebas-fuentes.md"):
            shutil.copyfile(check_stage1.PROJECT_DIR / "docs" / "etapa-0" / name, stage0 / name)
        for source in check_stage1.SOURCE_IDS:
            name = f"{source}.json"
            shutil.copyfile(check_stage1.SOURCE_DIR / name, self.folder / "fuentes" / name)
        for name in ("tarifas.json", "escenarios.json"):
            shutil.copyfile(check_stage1.SOURCE_DIR.parent / name, self.folder / name)

    def run_close(self):
        stdout = StringIO()
        with patch.object(check_stage1, "PROJECT_DIR", self.root), redirect_stdout(stdout):
            status = check_stage1.main(["--close"])
        return status, stdout.getvalue()

    def build_fixture(self, *, reference_type="en vivo", coverage="probado", missing_approval=None):
        # These fabricated records exercise the contract without reading an external service.
        live = reference_type == "en vivo"
        github_path = self.folder / "fuentes" / "github.json"
        github = json.loads((check_stage1.SOURCE_DIR / "github.json").read_text(encoding="utf-8"))
        github["estado"] = coverage if live else "pendiente"
        github["acceso"].update(estado="probado" if live else "pendiente", evidencia=["acceso-ficticio"])
        github["resultado_esperado"] = [
            {"muestra": "archivo-ficticio", "descripcion": "Archivo sintético de prueba"},
        ]
        github["cobertura"].update(
            estado=coverage if live else "pendiente",
            observada=[{
                "muestra": "archivo-ficticio", "consulta": "consulta ficticia",
                "resultado": "encontrado", "detalle": "Observación ficticia de la muestra",
                "referencia_resultado": "https://example.test/archivo", "evidencia": "cobertura-ficticia",
            }],
        )
        for id in ("acceso-ficticio", "cobertura-ficticia"):
            github["referencias"].append({
                "id": id, "tipo": reference_type, "fecha": "2026-11-29",
                "referencia": f"docs/etapa-1/{id}.md", "resumen": "Registro ficticio para la prueba",
            })
            (self.folder / f"{id}.md").write_text("Registro ficticio.\n", encoding="utf-8")
        github_path.write_text(json.dumps(github), encoding="utf-8")
        sources = {
            source: check_stage1.read_json(self.folder / "fuentes" / f"{source}.json")
            for source in check_stage1.SOURCE_IDS
        }
        matrix = [
            (
                source, entry["acceso"]["estado"], entry["cobertura"]["estado"],
                "Cuota de prueba", "Costo de prueba", f"[Ficha](fuentes/{source}.json)",
            )
            for source, entry in sources.items()
        ]
        (self.folder / "matriz.md").write_text(table(check_stage1.MATRIX_COLUMNS, matrix), encoding="utf-8")

        receipts = []

        def receipt(anchor, source, subject, text):
            if anchor == missing_approval:
                return "[Acta](#registro-ausente)"
            receipts.append(f"### {anchor}\n\nPropietario · 2026-11-29 · {source} · {subject}\n\n{text}\n")
            return f"[Acta](#{anchor})"

        decisions = [
            ("etapa-0", "cierre 0.7", "Aprobar alcance base", "aprobado",
             receipt("alcance-base", "etapa-0", "cierre 0.7", "Apruebo el alcance y cierro 0.7 en esta prueba."), "—", "—", "—"),
            ("github", "primer conector", "Elegir GitHub", "aprobado",
             receipt("primer-conector", "github", "primer conector", "Apruebo GitHub y el alcance de prueba autorizado."),
             "[acceso-ficticio](acceso-ficticio.md)", "[cobertura-ficticia](cobertura-ficticia.md)",
             receipt("costo-github", "github", "aceptación del costo", "Acepto GitHub Free a 0 USD dentro de la cuota incluida.")),
        ]
        for source in check_stage1.SOURCE_IDS:
            if source == "github" and coverage == "probado":
                status, approval = "conforme", "—"
            else:
                status = "excepción aprobada"
                approval = receipt(
                    f"alcance-{source}", source, "excepción de alcance",
                    f"Apruebo limitar la cobertura de {source} al alcance consignado para esta prueba.",
                )
            decisions.append((source, "alcance", "Resolver alcance", status, approval, "—", "—", "—"))
        (self.folder / "decisiones.md").write_text(
            table(check_stage1.CLOSE_COLUMNS, decisions) + "\n" + "\n".join(receipts), encoding="utf-8",
        )
        tariffs = check_stage1.read_json(self.folder / "tarifas.json")
        scenarios = check_stage1.read_json(self.folder / "escenarios.json")
        reports = check_stage1.evaluate_scenarios(scenarios, sources, tariffs)
        budget = check_stage1.render_budget(scenarios, reports, tariffs, sources)
        (self.folder / "presupuesto.md").write_text(budget, encoding="utf-8")

    def test_valid_closure_has_evidence_and_approvals(self):
        self.build_fixture()
        status, output = self.run_close()
        self.assertEqual(status, 0, output)
        self.assertIn("Etapa 1 cerrada. Primer conector aprobado · github", output)

    def test_missing_source_keeps_stage_pending(self):
        self.build_fixture()
        (self.folder / "fuentes" / "wayback.json").unlink()
        status, output = self.run_close()
        self.assertEqual(status, 1)
        self.assertIn("fuentes/wayback.json: archivo ausente", output)
        self.assertIn("faltan fichas válidas para auditar la estimación", output)

    def test_selected_connector_without_live_proof_stays_pending(self):
        for reference_type in ("documental", "simulada"):
            with self.subTest(reference_type=reference_type):
                self.build_fixture(reference_type=reference_type)
                status, output = self.run_close()
                self.assertEqual(status, 1)
                self.assertIn("falta prueba en vivo de acceso", output)
                self.assertIn("falta prueba en vivo de cobertura útil", output)

    def test_scope_exception_without_owner_approval_stays_pending(self):
        self.build_fixture(missing_approval="alcance-google")
        status, output = self.run_close()
        self.assertEqual(status, 1)
        self.assertIn("google, alcance: falta aprobación registrada del propietario", output)

    def test_restricted_but_useful_coverage_can_have_approved_exception(self):
        self.build_fixture(coverage="restringido")
        status, output = self.run_close()
        self.assertEqual(status, 0, output)

    def test_missing_cost_acceptance_stays_pending_even_for_free_plan(self):
        self.build_fixture(missing_approval="costo-github")
        status, output = self.run_close()
        self.assertEqual(status, 1)
        self.assertIn("github, costo del conector: falta aprobación registrada", output)

    def test_saved_budget_must_match_dated_estimate(self):
        self.build_fixture()
        path = self.folder / "presupuesto.md"
        path.write_text(path.read_text(encoding="utf-8").replace("2026-11-29", "2026-11-28"), encoding="utf-8")
        status, output = self.run_close()
        self.assertEqual(status, 1)
        self.assertIn("la estimación fechada guardada difiere", output)

    def test_stage_zero_needs_a_traceable_owner_decision(self):
        self.build_fixture(missing_approval="alcance-base")
        status, output = self.run_close()
        self.assertEqual(status, 1)
        self.assertIn("Etapa 0: falta aprobación registrada del propietario", output)


if __name__ == "__main__":
    unittest.main()
