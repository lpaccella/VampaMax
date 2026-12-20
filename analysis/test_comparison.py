"""Offline comparison, independent arithmetic and fail-closed authorization tests."""

from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from django.utils import timezone

from analysis.management.commands import compare_assessments as comparison
from analysis.prompts import PROMPT_VERSION
from analysis.schema import ASSESSMENT_SCHEMA_VERSION, CATEGORIES, validate_assessment


class ComparisonTests(SimpleTestCase):
    def setUp(self):
        self.corpus, self.digest = comparison.load_corpus()
        self.examples = [item for item in self.corpus['examples'] if item['split'] == 'evaluation']
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'fictional-manifest.json'
        now = timezone.now()
        self.manifest = dict(
            id='fictional-run-1', account='fictional-account', transport='mock',
            endpoint=comparison.ENDPOINT, approved_by='fictional-owner',
            approved_at=(now-timedelta(minutes=1)).isoformat(), expires_at=(now+timedelta(minutes=10)).isoformat(),
            retention_verified=True, corpus_sha256=self.digest, split='evaluation',
            sample_ids=[item['id'] for item in self.examples], models=list(comparison.MODELS),
            prompt_version=PROMPT_VERSION, schema_version=ASSESSMENT_SCHEMA_VERSION, rates=deepcopy(comparison.RATES),
            max_calls=20, max_input_tokens=16000, max_output_tokens=512, max_total_tokens=330240,
            max_call_usd='0.017024', max_total_usd='0.340480', max_seconds=120,
        )

    def run_command(self, command=None, **options):
        output = StringIO()
        call_command(command or comparison.Command(), stdout=output, **options)
        return json.loads(output.getvalue())

    def approved(self, manifest=None, command=None, **options):
        self.path.write_text(json.dumps(self.manifest if manifest is None else manifest))
        return self.run_command(command, run_approved='fictional-run-1', manifest=str(self.path), **options)

    def test_corpus_separates_examples_and_contains_reference_labels_and_edge_cases(self):
        examples = self.corpus['examples']
        dev = {e['fragment'] for e in examples if e['split'] == 'development'}
        evaluation = {e['fragment'] for e in examples if e['split'] == 'evaluation'}
        self.assertTrue(dev and evaluation)
        self.assertFalse(dev & evaluation)
        self.assertEqual(len({e['id'] for e in examples}), len(examples))
        self.assertEqual({e['human_labels']['category'] for e in self.examples}, set(CATEGORIES))
        for split in ('development', 'evaluation'):
            scenarios = {e['scenario'] for e in examples if e['split'] == split}
            self.assertTrue({'namesake', 'partial_reading', 'intentional_publication'} <= scenarios)
        for e in examples:
            self.assertTrue(e['human_labels']['reviewer'])
            self.assertTrue(e['human_labels']['rationale'])
            if e['scenario'] == 'partial_reading':
                self.assertTrue(e['coverage']['partial'])
                self.assertLess(e['coverage']['pages_read'], e['coverage']['page_count'])

    def test_default_runs_same_examples_with_real_provider_contract_and_no_network(self):
        calls = []
        original = comparison.simulated_transport
        def factory(item, model):
            transport = original(item, model)
            original_handler = transport.handler
            def handle(request):
                body = json.loads(request.content)
                self.assertIs(body['store'], False)
                self.assertEqual(body['tools'], [])
                self.assertEqual(body['tool_choice'], 'none')
                evidence = json.loads(body['input'][0]['content'][0]['text'])
                calls.append((model, item['id'], evidence))
                return original_handler(request)
            return httpx.MockTransport(handle)
        with patch.object(comparison, 'simulated_transport', side_effect=factory), patch('socket.create_connection', side_effect=AssertionError('Network forbidden')):
            report = self.run_command(split='all')
        self.assertEqual(report['mode'], 'simulation')
        self.assertEqual(report['calls'], 28)
        self.assertIsNone(report['thresholds'])
        left = [(id, evidence) for model,id,evidence in calls if model == comparison.MODELS[0]]
        right = [(id, evidence) for model,id,evidence in calls if model == comparison.MODELS[1]]
        self.assertEqual(left, right)
        serialized = json.dumps(report)
        for example in self.corpus['examples']:
            self.assertNotIn(example['fragment'], serialized)
        self.assertNotIn('fictional-comparison-key', serialized)
        self.assertNotIn('Fictional comparison summary.', serialized)
        for model in comparison.MODELS:
            self.assertEqual(set(report['models'][model]['splits']), {'development','evaluation'})

    def test_independently_recomputed_precision_false_positives_omissions_and_attribution(self):
        report = self.run_command()
        a, b = [report['models'][m]['splits']['evaluation'] for m in comparison.MODELS]
        self.assertEqual((a['true_positives'],a['false_positives'],a['omissions']), (5,2,1))
        self.assertEqual(a['false_positive_rate'], comparison.ratio(2,4))
        self.assertEqual(a['omission_rate'], comparison.ratio(1,6))
        self.assertEqual(a['attribution_accuracy'], comparison.ratio(9,10))
        self.assertEqual(a['precision_by_category']['contracts_commercial_information'], comparison.ratio(0,1))
        self.assertEqual(a['precision_by_category']['credentials_secrets'], comparison.ratio(1,1))
        self.assertEqual(a['precision_by_category']['personal_customer_data']['status'], 'zero_denominator')
        self.assertEqual((b['true_positives'],b['false_positives'],b['omissions']), (5,0,1))
        self.assertEqual(b['attribution_accuracy'], comparison.ratio(10,10))
        self.assertEqual(b['precision_by_category']['other']['status'], 'zero_denominator')
        for metrics in (a,b):
            self.assertEqual(metrics['known_cost_usd'], '0.004000')
            self.assertEqual(metrics['cost_per_item_usd'], '0.000400')
            self.assertEqual(metrics['useful_findings'], 4)
            self.assertEqual(metrics['cost_per_useful_finding_usd'], '0.001000')
            self.assertEqual(metrics['human_seconds']['missing_items'],10)
            self.assertEqual(metrics['human_seconds']['status'],'missing_measurements')

    def test_metric_arithmetic_marks_absent_measurements_and_zero_denominators(self):
        rows = [{'sample_id':e['id'],'category':None,'review':dict(flagged=None,attributed=None,useful=None,human_seconds=None),'cost_usd':None} for e in self.examples]
        measured = comparison.metrics(rows,self.examples)
        self.assertEqual(measured['missing_classification'],10)
        self.assertEqual(measured['missing_attribution'],10)
        self.assertIsNone(measured['attribution_accuracy']['value'])
        self.assertIsNone(measured['cost_per_item_usd'])
        self.assertIsNone(measured['cost_per_useful_finding_usd'])
        self.assertEqual(measured['cost_per_useful_status'],'missing_measurements')
        self.assertEqual(comparison.ratio(0,0)['status'],'zero_denominator')
        rows[0].update(category='credentials_secrets',cost_usd='1')
        rows[0]['review'].update(flagged=True,attributed=True,useful=True,human_seconds=12)
        measured = comparison.metrics(rows,self.examples)
        self.assertEqual(measured['human_seconds']['observed_total'],12)
        self.assertEqual(measured['human_seconds']['missing_items'],9)
        self.assertIsNone(measured['cost_per_item_usd'])

    def test_valid_exact_manifest_rehearses_only_mock_calls(self):
        report = self.approved()
        self.assertEqual(report['mode'],'approved_mock')
        self.assertEqual(report['calls'],20)
        self.assertEqual(report['committed_ceiling_usd'],'0.340480')
        self.assertIsNone(report['stopped'])

    def test_invalid_authorizations_make_zero_transport_calls(self):
        variants = [dict(), {'extra':'fictional-secret-marker'}, {'id':'wrong'}, {'account':'real-account'},
            {'transport':'http'}, {'endpoint':'https://example.test'}, {'approved_by':''},
            {'approved_at':'2026-01-01'}, {'expires_at':'2020-01-01T00:00:00+00:00'},
            {'approved_at':(timezone.now()+timedelta(days=1)).isoformat()},
            {'retention_verified':False}, {'corpus_sha256':'mismatch'}, {'split':'development'},
            {'sample_ids':list(reversed(self.manifest['sample_ids']))}, {'models':['unapproved']},
            {'prompt_version':'wrong'}, {'schema_version':'wrong'}, {'rates':{}},
            {'max_calls':19}, {'max_input_tokens':15999}, {'max_output_tokens':513},
            {'max_total_tokens':330239}, {'max_call_usd':'0.017023'}, {'max_total_usd':'0.340479'},
            {'max_seconds':0}, {'max_seconds':True}, {'max_seconds':3001},
            {'max_call_usd':'NaN'}, {'max_total_usd':'Infinity'}, {'max_total_usd':'-1'}]
        for changes in variants:
            manifest = deepcopy(self.manifest)
            if changes: manifest.update(changes)
            else: del manifest['approved_by']
            with self.subTest(changes=changes), patch.object(comparison,'evaluate') as send:
                with self.assertRaises(CommandError) as raised:
                    self.approved(manifest)
                send.assert_not_called()
                self.assertNotIn('fictional-secret-marker',str(raised.exception))

    def test_absent_unreadable_duplicate_or_wrongly_typed_manifest_rejected_before_send(self):
        with patch.object(comparison,'evaluate') as send:
            for options in ({'run_approved':'fictional-run-1'}, {'manifest':str(self.path)}, {'run_approved':''}, {'manifest':''},
                            {'run_approved':'fictional-run-1','manifest':str(self.path)}):
                with self.assertRaises(CommandError): self.run_command(**options)
            for text in ('{"id":"a","id":"b"}', 'null', '[]', '{}', '{'):
                self.path.write_text(text)
                with self.assertRaises(CommandError):
                    self.run_command(run_approved='fictional-run-1',manifest=str(self.path))
            send.assert_not_called()

    def test_network_transport_rejected_before_first_send(self):
        with patch.object(comparison,'evaluate') as send:
            command = comparison.Command(transport_factory=lambda **kw: object())
            with self.assertRaises(CommandError): self.approved(command=command)
            send.assert_not_called()

    def test_injected_mock_and_review_are_separate_and_missing_reviews_remain_unknown(self):
        lookup = {item['id']:item for item in self.examples}
        def factory(sample_id,model): return comparison.simulated_transport(lookup[sample_id],model)
        report = self.approved(command=comparison.Command(transport_factory=factory))
        metrics = report['models'][comparison.MODELS[0]]['splits']['evaluation']
        self.assertEqual(metrics['missing_classification'],10)
        self.assertTrue(metrics['missing_usefulness'])
        def review(sample_id,model,result):
            validate_assessment(result.assessment)
            return dict(flagged=False,attributed=False,useful=False,human_seconds=2)
        report = self.approved(command=comparison.Command(transport_factory=factory,review_provider=review))
        measured = report['models'][comparison.MODELS[0]]['splits']['evaluation']
        self.assertEqual(measured['human_seconds']['observed_total'],20)
        self.assertEqual(measured['human_seconds']['missing_items'],0)
        self.assertEqual(measured['cost_per_useful_status'],'zero_denominator')

    def test_uncertain_send_stops_without_retry_or_cost_claim(self):
        calls=[]
        def respond(request):
            calls.append(1)
            raise httpx.ReadTimeout('fictional-secret-marker',request=request)
        report=self.approved(command=comparison.Command(transport_factory=lambda **kw:httpx.MockTransport(respond)))
        self.assertEqual(len(calls),1)
        self.assertEqual(report['calls'],1)
        self.assertEqual(report['stopped'],'incomplete_or_unbounded_usage')
        row=report['models'][comparison.MODELS[0]]['rows'][0]
        self.assertIsNone(row['cost_usd'])
        self.assertEqual(report['committed_ceiling_usd'],'0.017024')
        self.assertNotIn('fictional-secret-marker',json.dumps(report))

    def test_expiry_and_duration_rechecked_before_send(self):
        now=timezone.now()
        manifest=deepcopy(self.manifest)
        manifest['approved_at']=(now-timedelta(seconds=1)).isoformat()
        manifest['expires_at']=(now+timedelta(seconds=1)).isoformat()
        with patch.object(comparison.timezone,'now',side_effect=[now,now+timedelta(seconds=2),now+timedelta(seconds=2)]), patch.object(comparison,'evaluate') as send:
            report=self.approved(manifest)
            send.assert_not_called()
            self.assertEqual(report['stopped'],'authorization_limit')
        with patch.object(comparison,'monotonic',side_effect=[0,121]), patch.object(comparison,'evaluate') as send:
            report=self.approved()
            send.assert_not_called()
            self.assertEqual(report['stopped'],'authorization_limit')

    def test_help_documents_authorization_and_live_boundary(self):
        for term in ('--run-approved','corpus_sha256','max_total_usd','max_total_tokens','retention_verified',
                     'approved_at','sample_ids','real execution remains disabled','human'):
            self.assertIn(term,comparison.HELP)

    def test_over_cap_usage_stops_before_second_send_and_preserves_known_bill(self):
        calls = []
        def respond(request):
            calls.append(1)
            item = self.examples[0]
            response = comparison.simulated_transport(item, comparison.MODELS[0]).handler(request)
            body = response.json()
            body['usage']['output_tokens'] = 513
            body['usage']['total_tokens'] = 713
            return httpx.Response(200,json=body)
        report = self.approved(command=comparison.Command(transport_factory=lambda **kw:httpx.MockTransport(respond)))
        self.assertEqual(len(calls),1)
        self.assertEqual(report['stopped'],'incomplete_or_unbounded_usage')
        row = report['models'][comparison.MODELS[0]]['rows'][0]
        self.assertEqual(row['usage']['output_tokens'],513)
        self.assertEqual(row['cost_usd'],'0.001226')
        self.assertEqual(report['committed_ceiling_usd'],'0.017024')

    def test_simulation_input_envelope_is_checked_before_transport_creation(self):
        with patch.object(comparison,'simulation_input_bound',return_value=16001), patch.object(comparison,'evaluate') as send:
            with self.assertRaises(CommandError): self.approved()
            send.assert_not_called()

    def test_transport_preparation_failure_never_sends_or_discloses_details(self):
        def factory(**kwargs): raise RuntimeError('fictional-secret-marker')
        with patch.object(comparison,'evaluate') as send:
            with self.assertRaises(CommandError) as raised:
                self.approved(command=comparison.Command(transport_factory=factory))
            self.assertNotIn('fictional-secret-marker',str(raised.exception))
            send.assert_not_called()
