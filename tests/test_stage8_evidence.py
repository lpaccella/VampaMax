"""Exercise the five Stage 8 CLI modes with fictional local receipts only."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import check_stage8


DAY = "2026-12-21"
SOURCES = ("google", "github", "gitlab", "postman", "shodan", "grayhatwarfare", "urlscan", "wayback")
RESULTS = ("A01", "A02", "A03", "A07", "A18", "A21", "A14", "A15",
           "browser", "restart", "application", "processor")


class Stage8EvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / "docs" / "etapa-8"
        self.cards = self.stage / "fuentes"
        self.cards.mkdir(parents=True)
        self.decisions = self.stage / "decisiones.md"
        self.act = self.stage / "aceptacion.md"
        template = check_stage8.PROJECT_DIR / "docs" / "etapa-8" / "fuentes" / "plantilla.json"
        self.template = template.read_text(encoding="utf-8")

    def run_cli(self, *args, expected=0):
        output = StringIO()
        with (
            patch.object(check_stage8, "PROJECT_DIR", self.root),
            redirect_stdout(output), redirect_stderr(output),
            patch("socket.socket", side_effect=AssertionError("unexpected network operation")),
        ):
            try:
                code = check_stage8.main(list(args))
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, output.getvalue())
        return output.getvalue()

    def pending(self, source="github"):
        return dict(json.loads(self.template), source_id=source, reviewed_on=DAY)

    def save(self, record, filename=None):
        path = self.cards / f"{filename or record['source_id']}.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def receipt(self, subject, kind, scope="", filename="decisiones.md"):
        anchor = f"{subject.lower()}-{kind}"
        with (self.stage / filename).open("a", encoding="utf-8") as file:
            file.write(f"### {anchor}\nStage 8 · {DAY} · {subject} · {kind}{scope}\n"
                       "Fictional scoped test record.\n\n")
        return f"{filename}#{anchor}"

    def real(self, source="github"):
        scope = " · demo · read"
        return dict(
            self.pending(source), status="real", reason="Both fictional samples found.",
            account_alias="demo", operation="read", capabilities=["indexed metadata"],
            limits=dict(max_calls=2, duration_seconds=30, max_cost=0, currency="USD"),
            authorization=self.receipt(source, "owner-authorized", scope),
            trial=dict(date=DAY, access=True, calls=2, duration_seconds=4, cost=0,
                       evidence=self.receipt(source, "real", scope)),
            coverage=dict(scope="two samples", expected={"own": "file-a", "other": "file-b"},
                          observed={"own": "file-a", "other": "file-b"}),
            cost_acceptance=self.receipt(source, "owner-accepted-cost", scope),
        )

    def exception(self, source="github"):
        return dict(
            self.pending(source), status="exception",
            exception=dict(scope="Deferred for this test", responsible="Fixture owner",
                           decision=self.receipt(source, "owner-approved-exception")),
        )

    def matrix(self, ids=SOURCES):
        rows = [f"| {key} | [record](fuentes/{key}.json) | Details |" for key in ids]
        path = self.stage / "matriz.md"
        path.write_text("| ID | Ficha | Scope |\n|---|---|---|\n" + "\n".join(rows), encoding="utf-8")

    def connectors(self):
        self.matrix()
        for source in SOURCES:
            self.save(self.real(source) if source == "github" else self.exception(source))

    def acceptance(self, ids=RESULTS, exception=None):
        rows = ["| ID | Status | UTC | Command | Exit | Omissions | Evidence |", "|---" * 7 + "|"]
        for key in ids:
            if key == exception:
                target = self.receipt(key, "owner-approved-exception")
                row = f"| {key} | exception | {DAY} | - | - | Fictional scope |"
            else:
                target = self.receipt(key, "passed", filename="regresion.md")
                row = f"| {key} | passed | {DAY} | fictional-test | 0 | none |"
            rows.append(f"{row} [details]({target}) |")
        self.act.write_text("\n".join(rows), encoding="utf-8")

    def test_pending_template_passes_review_only(self):
        self.save(self.pending())
        self.assertIn("github: pending", self.run_cli("--review", "github"))
        self.assertIn("pending", self.run_cli("--source", "github", expected=1))

    def test_cli_rejects_unknown_id_and_mixed_modes(self):
        for args in (("--source", "other"), ("--review", "../other"), ("--matrix", "--close"), ()):
            with self.subTest(args=args):
                self.run_cli(*args, expected=2)

    def test_invalid_json_and_duplicate_keys(self):
        path = self.cards / "github.json"
        for value in ("{", '{"a":1,"a":2}', '{"a":NaN}', "[]"):
            with self.subTest(value=value):
                path.write_text(value, encoding="utf-8")
                self.run_cli("--review", "github", expected=1)

    def test_invalid_review_fields(self):
        for name, value in (("source_id", "gitlab"), ("reviewed_on", "2026-02-29"),
                            ("reason", " "), ("capabilities", [None]), ("limits", []),
                            ("status", "approved"), ("references", [{}])):
            with self.subTest(name=name):
                self.save(dict(self.pending(), **{name: value}), "github")
                self.run_cli("--review", "github", expected=1)

    def test_documentary_simulated_and_historical_evidence_stay_pending(self):
        record = self.pending()
        self.decisions.write_text("### old\nHistorical reference.\n", encoding="utf-8")
        for kind, target in (("documentary", "https://docs.example.invalid/terms"),
                             ("historical", "decisiones.md#old"), ("simulated", "decisiones.md")):
            record["references"].append(dict(kind=kind, target=target, date=DAY, summary="Context"))
        self.save(record)
        self.assertIn("documentary, historical, simulated", self.run_cli("--review", "github"))
        self.run_cli("--source", "github", expected=1)

    def test_broken_or_external_local_references_block_even_review(self):
        self.decisions.write_text("### local\nTest\n", encoding="utf-8")
        for target in ("missing.md", "decisiones.md#missing", "https://example.invalid/x.md",
                       "//example.invalid/x.md", "/outside.md", "../../../outside.md"):
            with self.subTest(target=target):
                ref = dict(kind="simulated", target=target, date=DAY, summary="Test")
                self.save(dict(self.pending(), references=[ref]))
                self.assertIn("references[0]", self.run_cli("--review", "github", expected=1))

    def test_matrix_requires_eight_unique_ids_and_matching_files(self):
        self.matrix()
        for source in SOURCES:
            self.save(self.pending(source))
        self.run_cli("--matrix")
        self.run_cli("--connectors", expected=1)
        for ids in (SOURCES[:-1], SOURCES + ("google",), SOURCES[:-1] + ("other",)):
            with self.subTest(ids=ids):
                self.matrix(ids)
                self.assertIn("matriz.md", self.run_cli("--matrix", expected=1))
        self.matrix()
        self.save(self.pending("github"), "gitlab")
        self.assertIn("source_id", self.run_cli("--matrix", expected=1))

    def test_missing_source_blocks_all_aggregate_modes(self):
        self.connectors()
        (self.cards / "wayback.json").unlink()
        for mode in ("--matrix", "--connectors", "--close"):
            with self.subTest(mode=mode):
                self.assertIn("wayback.json", self.run_cli(mode, expected=1))

    def test_matrix_blocks_extra_file_and_wrong_card_link(self):
        self.connectors()
        duplicate = self.save(self.pending("github"), "copy")
        self.assertIn("unexpected source file", self.run_cli("--matrix", expected=1))
        duplicate.unlink()
        matrix = self.stage / "matriz.md"
        rows = matrix.read_text(encoding="utf-8").replace("github.json", "gitlab.json")
        matrix.write_text(rows, encoding="utf-8")
        self.assertIn("wrong source link", self.run_cli("--matrix", expected=1))

    def test_aggregate_identifies_real_and_excepted_sources(self):
        self.connectors()
        self.assertIn("github: real", self.run_cli("--source", "github"))
        self.assertIn("google: exception", self.run_cli("--source", "google"))
        result = self.run_cli("--connectors")
        self.assertEqual(result.count(": exception"), 7)
        self.assertEqual(result.count(": real"), 1)
        self.save(self.pending("shodan"))
        self.assertIn("shodan: pending", self.run_cli("--connectors", expected=1))

    def test_relabeling_a_simulation_as_real_does_not_work(self):
        record = self.real()
        for kind in ("simulated", "documentary", "historical"):
            with self.subTest(kind=kind):
                record["trial"]["evidence"] = self.receipt("github", kind, " · demo · read")
                self.save(record)
                self.assertIn("evidence type", self.run_cli("--source", "github", expected=1))

    def test_requires_real_access_and_every_matching_sample(self):
        record = self.real()
        record["trial"]["access"] = False
        self.save(record)
        self.run_cli("--source", "github", expected=1)
        record["trial"]["access"] = True
        for observed in ({}, {"own": "file-a"}, {"own": "file-a", "other": "file-x"}):
            with self.subTest(observed=observed):
                record["coverage"]["observed"] = observed
                self.save(record)
                self.assertIn("sample", self.run_cli("--source", "github", expected=1))

    def test_receipts_must_match_source_account_and_operation_even_at_zero_cost(self):
        record = self.real()
        for key, value in (("authorization", None), ("cost_acceptance", None),
                           ("account_alias", "another"), ("operation", "other"),
                           ("authorization", record["cost_acceptance"]),
                           ("cost_acceptance", "decisiones.md#missing"),
                           ("authorization", self.receipt("google", "owner-authorized", " · demo · read"))):
            with self.subTest(key=key):
                self.save(dict(record, **{key: value}))
                self.run_cli("--source", "github", expected=1)

    def test_trial_limits_and_dates(self):
        record = self.real()
        for key, value in (("calls", True), ("calls", 3), ("cost", 0.01), ("duration_seconds", 31),
                           ("date", "2026-12-20"), ("date", "2026-12-22")):
            with self.subTest(key=key, value=value):
                self.save(dict(record, trial=dict(record["trial"], **{key: value})))
                self.run_cli("--source", "github", expected=1)

    def test_missing_or_unbounded_authorization_limits(self):
        record = self.real()
        for key, value in (("max_calls", None), ("max_cost", -1), ("max_cost", None),
                           ("duration_seconds", 0), ("currency", "usd")):
            with self.subTest(key=key):
                self.save(dict(record, limits=dict(record["limits"], **{key: value})))
                self.run_cli("--source", "github", expected=1)

    def test_pending_trial_does_not_count_as_acceptance(self):
        record = self.real()
        record["coverage"]["observed"] = {"own": "file-a"}
        record.update(status="pending", cost_acceptance=None)
        self.save(record)
        self.assertIn("pending (real trial)", self.run_cli("--review", "github"))
        self.run_cli("--source", "github", expected=1)

    def test_example_or_ambiguous_decision_cannot_approve_an_exception(self):
        self.save(self.exception())
        receipt = self.decisions.read_text(encoding="utf-8")
        for content in (f"```markdown\n{receipt}```", receipt + receipt):
            self.decisions.write_text(content, encoding="utf-8")
            self.assertIn("heading link", self.run_cli("--source", "github", expected=1))

    def test_stage_one_deferral_and_wrong_owner_decision_are_invalid(self):
        record = self.exception()
        prior = self.stage.parent / "etapa-1"
        prior.mkdir()
        (prior / "decisiones.md").write_text("### old\nStage 1 deferral.\n", encoding="utf-8")
        for link in ("../etapa-1/decisiones.md#old", self.receipt("github", "deferred"),
                     self.receipt("gitlab", "owner-approved-exception"), "decisiones.md#missing"):
            with self.subTest(link=link):
                record["exception"]["decision"] = link
                self.save(record)
                self.run_cli("--source", "github", expected=1)

    def test_close_checks_every_result_including_regressions_and_suites(self):
        self.connectors()
        self.acceptance()
        complete = self.act.read_text(encoding="utf-8").splitlines()
        for key in RESULTS:
            with self.subTest(key=key):
                partial = [row for row in complete if not row.startswith(f"| {key} |")]
                self.act.write_text("\n".join(partial), encoding="utf-8")
                self.assertIn(key, self.run_cli("--close", expected=1))

    def test_close_requires_success_and_local_receipts_for_each_result(self):
        self.connectors()
        self.acceptance()
        complete = self.act.read_text(encoding="utf-8")
        for before, after in (("| 0 |", "| 1 |"), ("passed", "pending"),
                              ("#a01-passed", "#a02-passed"), ("#restart-passed", "#missing"),
                              ("regresion.md", "https://example.invalid/test.md")):
            with self.subTest(after=after):
                self.act.write_text(complete.replace(before, after, 1), encoding="utf-8")
                self.run_cli("--close", expected=1)

    def test_positive_closure_and_pending_connector(self):
        self.connectors()
        self.acceptance()
        result = self.run_cli("--close")
        for key in RESULTS:
            self.assertIn(f"{key}: passed", result)
        self.save(self.pending())
        self.run_cli("--close", expected=1)

    def test_fenced_example_table_and_required_suite_exception_cannot_close_stage(self):
        self.connectors()
        self.acceptance(exception="processor")
        self.assertIn("processor: invalid exception", self.run_cli("--close", expected=1))
        body = self.act.read_text(encoding="utf-8")
        self.act.write_text(f"~~~\n{body}\n~~~", encoding="utf-8")
        self.assertIn("expected one table", self.run_cli("--close", expected=1))

    def test_exception_stays_identifiable_and_needs_its_own_decision(self):
        self.connectors()
        self.acceptance(exception="A02")
        self.assertIn("A02: exception", self.run_cli("--close"))
        content = self.act.read_text(encoding="utf-8").replace("#a02-owner", "#google-owner")
        self.act.write_text(content, encoding="utf-8")
        self.run_cli("--close", expected=1)


if __name__ == "__main__":
    unittest.main()
