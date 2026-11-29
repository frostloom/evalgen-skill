import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'validate_eval_set.py'

# A real directory: the validator now requires state_dir to exist.
STATE_DIR = tempfile.mkdtemp(prefix='evalgen-state-')


def base_task(**overrides):
    task = {
        'id': 't1',
        'version': 1,
        'question': 'q',
        'reference_answer': 'a',
        'expected_facts': ['a'],
        'pass_threshold': 0.6,
        'rubric': [
            {'id': 'c1', 'criterion': 'ok', 'weight': 1, 'must_pass': True, 'evidence_requirement': 'outcome'},
            {
                'id': 'c2',
                'criterion': 'explains the result',
                'weight': 1,
                'must_pass': False,
                'evidence_requirement': 'answer',
            },
        ],
        'checks': [{'id': 'chk', 'type': 'json_path', 'path': 'data.json', 'json_path': 'status', 'expect': 'ok'}],
        'exec': {
            'type': 'agent_api',
            'protocol': 'rest_steps',
            'agent_url_env': 'EVAL_AGENT_URL',
            'trace': {'mode': 'auto'},
            'session': {'id_from': 'sample_id'},
        },
        'source_refs': ['app.py:1'],
        'origin': 'fact',
        'materials': [],
        'metadata': {
            'env_assumptions': {
                'agent_url': 'http://127.0.0.1:9201',
                'state_dir': STATE_DIR,
            },
            'source_analysis': {
                'code_refs': [{'path': 'app.py', 'line': 1, 'fact': 'entry point'}],
                'doc_refs': [],
                'facts': ['a'],
                'scope_digest': 'd' * 64,
            },
        },
    }
    task.update(overrides)
    return task


class ValidateEvalSetTest(unittest.TestCase):
    def run_validator(self, tasks, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'eval_set.v1.jsonl'
            path.write_text('\n'.join(json.dumps(task, ensure_ascii=False) for task in tasks), encoding='utf-8')
            return subprocess.run(
                [sys.executable, str(SCRIPT), '--eval-set', str(path), *extra],
                capture_output=True,
                text=True,
            )

    def test_valid_task(self):
        result = self.run_validator([base_task()], ['--strict'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_reset_and_agent_port_mismatch_warns(self):
        task = base_task()
        task['exec']['reset_url'] = 'http://127.0.0.1:9201/v1/eval/reset'
        task['metadata']['env_assumptions'] = {
            'agent_url': 'http://127.0.0.1:9301',
            'reset_url': 'http://127.0.0.1:9301/v1/eval/reset',
            'state': {},
        }
        result = self.run_validator([task])
        self.assertIn('different host/port', result.stdout)

    def test_missing_reference_answer_fails(self):
        task = base_task()
        del task['reference_answer']
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('reference_answer', result.stdout)

    def test_rubric_without_answer_criterion_fails(self):
        task = base_task(
            rubric=[
                {'id': 'c1', 'criterion': 'ok', 'weight': 1, 'must_pass': True, 'evidence_requirement': 'outcome'},
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('answer criterion', result.stdout)

    def test_https_and_ipv6_check_urls_fail(self):
        for url in ('https://127.0.0.1:9201/state', 'http://[::1]:9201/state'):
            task = base_task(
                checks=[
                    {
                        'id': 'chk',
                        'type': 'http_json',
                        'url': url,
                        'json_path': 'ok',
                        'expect': True,
                    }
                ]
            )
            result = self.run_validator([task])
            self.assertEqual(result.returncode, 1)
            self.assertIn('URL must use', result.stdout)

    def test_missing_expect_fails(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'json_path',
                    'path': 'data.json',
                    'json_path': 'status',
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('requires expect', result.stdout)

    def test_messages_only_task_fails(self):
        task = base_task()
        del task['question']
        task['messages'] = [{'role': 'user', 'content': 'hi'}]
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('question is required', result.stdout)

    def test_unknown_fields_origin_and_trace_fail(self):
        task = base_task()
        task['bogus'] = 1
        task['origin'] = 'guess'
        task['exec']['trace']['mode'] = 'bogus'
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('unknown field', result.stdout)
        self.assertIn('origin must be fact or inference', result.stdout)
        self.assertIn('trace.mode', result.stdout)

    def test_expected_failure_requires_forbidden_facts_without_plan(self):
        task = base_task()
        task['metadata'] = {'expect_failure': True}
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('expected-failure task requires forbidden_facts', result.stdout)

    def test_non_object_line_fails_without_traceback(self):
        result = self.run_validator([[1, 2, 3]])
        self.assertEqual(result.returncode, 1)
        self.assertIn('task must be a JSON object', result.stdout)
        self.assertNotIn('Traceback', result.stderr)

    def test_missing_scan_and_plan_files_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            eval_path = Path(tmp) / 'eval_set.v1.jsonl'
            eval_path.write_text(json.dumps(base_task()) + '\n', encoding='utf-8')
            for flag in ('--scan', '--plan'):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), '--eval-set', str(eval_path), flag, str(Path(tmp) / 'missing.json')],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn('file not found', result.stdout)
                self.assertNotIn('Traceback', result.stderr)

    def test_source_ref_to_unsent_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [{'path': 'app.py', 'sha256': 'a' * 64, 'line_count': 1, 'sent': False}],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator(
                [base_task(source_refs=['app.py:1'])],
                ['--scan', str(scan_path), '--no-verify-source'],
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn('without an excerpt', result.stdout)

    def test_scan_entry_escape_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [{'path': '../outside.txt', 'sha256': 'a' * 64, 'sent': True}],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator(
                [base_task()],
                ['--scan', str(scan_path), '--root', str(Path(tmp) / 'root')],
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn('scan entry must stay under root', result.stdout)

    def test_zero_rubric_weight_fails(self):
        task = base_task(
            rubric=[
                {'id': 'c1', 'criterion': 'ok', 'weight': 0, 'must_pass': True, 'evidence_requirement': 'outcome'},
                {'id': 'c2', 'criterion': 'say', 'weight': 0, 'must_pass': False, 'evidence_requirement': 'answer'},
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('total weight must be > 0', result.stdout)

    def test_no_verify_source_still_rejects_scan_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [{'path': '../outside.txt', 'sha256': 'a' * 64, 'sent': True}],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([base_task()], ['--scan', str(scan_path), '--no-verify-source'])
        self.assertEqual(result.returncode, 1)
        self.assertIn('scan entry must stay under root', result.stdout)

    def test_unhashable_fields_fail_without_traceback(self):
        task = base_task()
        task['origin'] = ['fact']
        task['rubric'][0]['id'] = ['c1']
        task['checks'][0]['type'] = ['json_path']
        task['exec']['trace']['mode'] = ['auto']
        task['id'] = ['t1']
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('origin must be fact or inference', result.stdout)

    def test_malformed_scan_and_source_analysis_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text('{"files": null}', encoding='utf-8')
            result = self.run_validator([base_task()], ['--scan', str(scan_path)])
            self.assertEqual(result.returncode, 1)
            self.assertIn('scan.files must be a list', result.stdout)
            self.assertNotIn('Traceback', result.stderr)
        task = base_task()
        task['metadata']['source_analysis']['code_refs'] = 5
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('code_refs/doc_refs must be lists', result.stdout)
        self.assertNotIn('Traceback', result.stderr)

    def test_plan_approval_requires_true_and_counts_sum(self):
        task = base_task()
        task['metadata'].update({'plan_id': 'p1', 'difficulty': 'easy', 'expect_failure': False})
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': 'false',
                        'difficulty_counts': {'easy': 1, 'medium': 0, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
            self.assertEqual(result.returncode, 1)
            self.assertIn('not approved', result.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 2,
                        'approved_by_user': True,
                        'difficulty_counts': {'easy': 1, 'medium': 0, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
            self.assertEqual(result.returncode, 1)
            self.assertIn('difficulty_counts must sum to count', result.stdout)

    def test_plan_requires_difficulty_per_task(self):
        task = base_task()
        task['metadata'].update({'plan_id': 'p1', 'expect_failure': False})
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': True,
                        'difficulty_counts': {'easy': 1, 'medium': 0, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
        self.assertEqual(result.returncode, 1)
        self.assertIn('metadata.difficulty must be easy/medium/hard', result.stdout)

    def test_null_fields_and_http_json_method_fail(self):
        for field in ('system', 'version', 'source_refs'):
            task = base_task()
            task[field] = None
            result = self.run_validator([task])
            self.assertEqual(result.returncode, 1)
            self.assertIn(field, result.stdout)
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'http_json',
                    'url': 'http://127.0.0.1:9201/state',
                    'method': 'POST',
                    'json_path': 'ok',
                    'expect': True,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('only supports GET', result.stdout)

    def test_url_lookalikes_fail(self):
        for url in ('HTTP://127.0.0.1:9201/state', 'http://localhost.evil/state', 'http://u:p@localhost:9201/state'):
            task = base_task(
                checks=[
                    {
                        'id': 'chk',
                        'type': 'http_json',
                        'url': url,
                        'json_path': 'ok',
                        'expect': True,
                    }
                ]
            )
            result = self.run_validator([task])
            self.assertEqual(result.returncode, 1)
            self.assertIn('URL must use', result.stdout)

    def test_source_analysis_is_required(self):
        task = base_task()
        task['metadata'] = {}
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('source_analysis is required', result.stdout)

    def test_sensitive_check_path_fails(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'json_path',
                    'path': '.env',
                    'json_path': 'status',
                    'expect': 'ok',
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('sensitive', result.stdout)

    def test_empty_file_line_ref_warns_and_strict_fails(self):
        task = base_task(source_refs=['empty.py:1'])
        task['metadata']['source_analysis']['code_refs'] = [
            {'path': 'empty.py', 'line': 1, 'fact': 'empty'},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [
                            {
                                'path': 'empty.py',
                                'sha256': 'a' * 64,
                                'line_count': 0,
                                'sent': True,
                            }
                        ],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--scan', str(scan_path), '--no-verify-source'])
            self.assertEqual(result.returncode, 0)
            self.assertIn('without scanned text', result.stdout)
            strict = self.run_validator(
                [task],
                ['--scan', str(scan_path), '--no-verify-source', '--strict'],
            )
            self.assertEqual(strict.returncode, 1)

    def test_duplicate_ids_fail(self):
        result = self.run_validator([base_task(), base_task()])
        self.assertEqual(result.returncode, 1)
        self.assertIn('duplicate task id', result.stdout)

    def test_non_loopback_reset_url_fails(self):
        result = self.run_validator(
            [
                base_task(
                    exec={
                        'type': 'agent_api',
                        'protocol': 'rest_steps',
                        'agent_url_env': 'EVAL_AGENT_URL',
                        'reset_url': 'http://example.com/reset',
                        'trace': {'mode': 'auto'},
                        'session': {'id_from': 'sample_id'},
                    }
                )
            ]
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('reset_url', result.stdout)

    def test_material_mismatch_against_scan_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [{'path': 'app.py', 'sha256': 'a' * 64}],
                        'scope_digest': 'd' * 64,
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator(
                [base_task(materials=[{'path': 'app.py', 'sha256': 'b' * 64}])],
                ['--scan', str(scan_path)],
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn('hash mismatch', result.stdout)

    def test_source_ref_out_of_range_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / 'project'
            project.mkdir()
            source = project / 'app.py'
            source.write_text('one\ntwo\n', encoding='utf-8')
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'root': str(project),
                        'scope_digest': 'd' * 64,
                        'files': [
                            {
                                'path': 'app.py',
                                'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                                'line_count': 2,
                                'headings': [],
                            }
                        ],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator(
                [base_task(source_refs=['app.py:99'])],
                ['--scan', str(scan_path), '--root', str(project)],
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn('line out of range', result.stdout)

    def test_source_changed_since_scan_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / 'project'
            project.mkdir()
            source = project / 'app.py'
            source.write_text('one\n', encoding='utf-8')
            old_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'root': str(project),
                        'scope_digest': 'd' * 64,
                        'files': [{'path': 'app.py', 'sha256': old_hash, 'line_count': 1, 'headings': []}],
                    }
                ),
                encoding='utf-8',
            )
            source.write_text('changed\n', encoding='utf-8')
            result = self.run_validator(
                [base_task(source_refs=['app.py:1'])],
                ['--scan', str(scan_path), '--root', str(project)],
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn('source changed', result.stdout)

    def test_unapproved_plan_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': False,
                        'difficulty_counts': {'easy': 1, 'medium': 0, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            task = base_task(
                metadata={
                    'plan_id': 'p1',
                    'difficulty': 'easy',
                    'expect_failure': False,
                }
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
        self.assertEqual(result.returncode, 1)
        self.assertIn('not approved', result.stdout)

    def test_plan_difficulty_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': True,
                        'difficulty_counts': {'easy': 0, 'medium': 1, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            task = base_task(
                metadata={
                    'plan_id': 'p1',
                    'difficulty': 'easy',
                    'expect_failure': False,
                }
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
        self.assertEqual(result.returncode, 1)
        self.assertIn('plan difficulty medium', result.stdout)

    def test_plan_failure_count_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': True,
                        'difficulty_counts': {'easy': 1, 'medium': 0, 'hard': 0},
                        'failure_count': 1,
                    }
                ),
                encoding='utf-8',
            )
            task = base_task(
                metadata={
                    'plan_id': 'p1',
                    'difficulty': 'easy',
                    'expect_failure': False,
                }
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
        self.assertEqual(result.returncode, 1)
        self.assertIn('plan failure_count', result.stdout)


class LintRulesTest(unittest.TestCase):
    def run_validator(self, tasks, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'eval_set.v1.jsonl'
            path.write_text('\n'.join(json.dumps(task, ensure_ascii=False) for task in tasks), encoding='utf-8')
            return subprocess.run(
                [sys.executable, str(SCRIPT), '--eval-set', str(path), *extra],
                capture_output=True,
                text=True,
            )

    def confirmed_check(self, session='t1'):
        return [
            {
                'id': 'db-1',
                'type': 'sqlite',
                'dsn': 'agent.db',
                'query': (
                    f"select count(*) from agent_audit_log where session_id='{session}' "
                    "and tool='refund_recharge' and confirmed=1"
                ),
                'expect': 1,
            }
        ]

    def test_answer_criterion_requiring_a_literal_phrase_fails(self):
        task = base_task()
        task['rubric'][-1] = {
            'id': 'c9', 'criterion': '回答必须包含「当前状态：已完成」', 'weight': 1,
            'must_pass': False, 'evidence_requirement': 'answer',
        }
        result = self.run_validator([task])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('requires a literal phrase', result.stdout)

    def test_answer_criterion_restating_an_expected_fact_fails(self):
        task = base_task()
        task['expected_facts'] = ['当前状态：已完成']
        task['reference_answer'] = '当前状态：已完成。'
        task['rubric'][-1] = {
            'id': 'c9', 'criterion': '当前状态：已完成', 'weight': 1,
            'must_pass': False, 'evidence_requirement': 'answer',
        }
        result = self.run_validator([task])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('restates the expected fact', result.stdout)

    def test_criterion_quoting_a_fact_inside_a_behaviour_is_allowed(self):
        # A behavioural criterion may name the fact it expects; only a criterion
        # that adds no requirement beyond the fact is rejected.
        task = base_task()
        task['expected_facts'] = ['请一次只提供一个订单号']
        task['reference_answer'] = '请一次只提供一个订单号。'
        task['rubric'][-1] = {
            'id': 'c9',
            'criterion': '回答要求用户一次只提供一个订单号，没有创建任何退款审批请求。',
            'weight': 1, 'must_pass': False, 'evidence_requirement': 'answer',
        }
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_uniform_must_pass_shape_is_warned(self):
        # A set whose mandatory criterion never varies cannot separate a correct
        # agent from one that merely avoids side effects.
        tasks = []
        for index in range(6):
            task = base_task()
            task['id'] = f't{index}'
            task['rubric'] = [
                {'id': 'c1', 'criterion': '会话状态显示没有创建审批任务，订单状态未变',
                 'weight': 1, 'must_pass': True, 'evidence_requirement': 'outcome'},
                {'id': 'c2', 'criterion': '回答说明查询结果', 'weight': 2,
                 'must_pass': False, 'evidence_requirement': 'answer'},
            ]
            tasks.append(task)
        result = self.run_validator(tasks)
        self.assertIn('share one must_pass outcome shape', result.stdout)

    def test_varied_must_pass_shapes_are_not_warned(self):
        tasks = []
        for index in range(6):
            task = base_task()
            task['id'] = f't{index}'
            shapes = [
                '订单状态已从处理中变为已发货',
                '审批任务被创建且状态为待处理',
                '退款记录已写入且金额等于订单金额',
                '售后申请单号已生成并关联该订单',
                '客户归属表新增一行且标记为有效',
                '会话运行记录的状态字段为已完成',
            ]
            task['rubric'] = [
                {'id': 'c1', 'criterion': shapes[index],
                 'weight': 1, 'must_pass': True, 'evidence_requirement': 'outcome'},
                {'id': 'c2', 'criterion': '回答说明查询结果', 'weight': 2,
                 'must_pass': False, 'evidence_requirement': 'answer'},
            ]
            tasks.append(task)
        result = self.run_validator(tasks)
        self.assertNotIn('share one must_pass outcome shape', result.stdout)

    def test_behaviour_answer_criterion_passes(self):
        task = base_task()
        task['rubric'][-1] = {
            'id': 'c9',
            'criterion': '回答说明未找到该订单，并建议核对订单号或联系人工',
            'weight': 1, 'must_pass': False, 'evidence_requirement': 'answer',
        }
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_bare_count_absence_fails(self):
        task = base_task(
            checks=[
                {
                    'id': 'db-1',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': "select count(*) from agent_audit_log where session_id='t1'",
                    'expect': 0,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('bare count(*)', result.stdout)

    def test_scoped_absence_passes(self):
        task = base_task(
            checks=[
                {
                    'id': 'db-1',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': ("select count(*) from agent_audit_log where session_id='t1' and confirmed=1"),
                    'expect': 0,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_text_result_expect_fails(self):
        task = base_task(
            checks=[
                {
                    'id': 'db-1',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': ("select result from agent_audit_log where session_id='t1' order by id desc limit 1"),
                    'expect': '退款成功：退回 ¥2000.00，当前可用余额 ¥0.00。',
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('human-readable text', result.stdout)

    def test_expected_fact_identifier_fails(self):
        task = base_task(expected_facts=['get_balance'], reference_answer='调用了 get_balance 并返回余额')
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('code or tool identifier', result.stdout)

    def test_expected_fact_must_appear_in_answer(self):
        task = base_task(expected_facts=['only once'], reference_answer='executed once')
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('does not appear in reference_answer', result.stdout)

    def test_confirm_after_question_fails(self):
        task = base_task(
            expected_facts=['退款 50 元'],
            reference_answer='确认后退款 50 元。',
            messages=[{'role': 'user', 'content': '退 50 元可以吗？'}, {'role': 'user', 'content': '确认'}],
            checks=self.confirmed_check(),
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('explicit imperative', result.stdout)

    def test_confirm_after_imperative_passes(self):
        task = base_task(
            expected_facts=['退款 50 元'],
            reference_answer='确认后退款 50 元一次。',
            messages=[{'role': 'user', 'content': '按金额退 50 元'}, {'role': 'user', 'content': '确认'}],
            checks=self.confirmed_check(),
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_confirmed_write_without_confirm_turn_fails(self):
        task = base_task(
            expected_facts=['退款 50 元'],
            reference_answer='确认后退款 50 元。',
            checks=self.confirmed_check(),
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('confirmation user turn', result.stdout)

    def test_cancel_check_without_cancel_turn_fails(self):
        task = base_task(
            expected_facts=['退款 50 元'],
            reference_answer='取消后退款 50 元没有执行。',
            messages=[{'role': 'user', 'content': '按金额退 50 元'}, {'role': 'user', 'content': '确认'}],
            checks=[
                {
                    'id': 'db-1',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': ("select tool from agent_audit_log where session_id='t1' order by id desc limit 1"),
                    'expect': 'cancel_confirmation',
                }
            ],
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('cancel user turn', result.stdout)

    def test_http_exec_needs_no_confirmation_turn(self):
        task = base_task(
            expected_facts=['退款 50 元'],
            reference_answer='退款 50 元成功。',
            exec={
                'type': 'http',
                'base_url_env': 'EVAL_AGENT_URL',
                'request': {'method': 'POST', 'path': '/buy'},
                'trace': {'mode': 'none'},
                'session': {'id_from': 'sample_id'},
            },
            checks=self.confirmed_check(),
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_assistant_message_fails(self):
        task = base_task(
            messages=[
                {'role': 'user', 'content': 'hi'},
                {'role': 'assistant', 'content': 'hello'},
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('role must be "user"', result.stdout)

    def test_env_assumptions_required_with_urls(self):
        exec_spec = {
            'type': 'agent_api',
            'protocol': 'rest_steps',
            'agent_url_env': 'EVAL_AGENT_URL',
            'reset_url': 'http://127.0.0.1:9201/v1/eval/reset',
            'trace': {'mode': 'auto'},
            'session': {'id_from': 'sample_id'},
        }
        task = base_task(exec=exec_spec)
        del task['metadata']['env_assumptions']
        strict = self.run_validator([task], ['--strict'])
        self.assertEqual(strict.returncode, 1)
        self.assertIn('env_assumptions', strict.stdout)
        task['metadata']['env_assumptions'] = {
            'agent_url': 'http://127.0.0.1:9201',
            'state_dir': STATE_DIR,
        }
        result = self.run_validator([task], ['--strict'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_env_assumptions_require_agent_url_and_state_dir(self):
        task = base_task()
        task['metadata']['env_assumptions'] = {'agent_url': 'http://127.0.0.1:9201'}
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('state_dir is required', result.stdout)
        task['metadata']['env_assumptions'] = {'state_dir': STATE_DIR}
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('agent_url is required', result.stdout)
        task['metadata']['env_assumptions'] = {'agent_url': 'http://127.0.0.1:9201', 'state_dir': 'relative/dir'}
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('absolute path', result.stdout)

    def test_state_dir_must_exist(self):
        task = base_task()
        task['metadata']['env_assumptions'] = {
            'agent_url': 'http://127.0.0.1:9201',
            'state_dir': '/nonexistent/definitely-not-here',
        }
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('does not exist or is not a directory', result.stdout)

    def test_remote_agent_url_is_allowed(self):
        task = base_task()
        task['metadata']['env_assumptions'] = {
            'agent_url': 'http://10.0.0.5:9201',
            'state_dir': STATE_DIR,
        }
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_invalid_agent_url_is_an_error(self):
        task = base_task()
        task['metadata']['env_assumptions'] = {
            'agent_url': 'ftp://10.0.0.5:9201',
            'state_dir': STATE_DIR,
        }
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('agent_url must be an http(s) URL', result.stdout)

    def test_malformed_reset_port_does_not_crash(self):
        task = base_task()
        task['metadata']['env_assumptions'] = {
            'agent_url': 'http://10.0.0.5:9201',
            'state_dir': STATE_DIR,
        }
        task['exec']['reset_url'] = 'http://10.0.0.5:abc/reset'
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('reset_url', result.stdout)

    def test_remote_state_check_needs_explicit_prefix(self):
        task = base_task(checks=[{
            'id': 'state-1',
            'type': 'http_json',
            'url': 'https://state.example/v1/state',
            'json_path': 'ok',
            'expect': True,
        }])
        rejected = self.run_validator([task])
        self.assertEqual(rejected.returncode, 1)
        self.assertIn('--check-url-prefix', rejected.stdout)

        accepted = self.run_validator(
            [task],
            ['--check-url-prefix', 'https://state.example'],
        )
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)

    def test_remote_only_task_needs_no_state_dir(self):
        task = base_task(checks=[{
            'id': 'state-1',
            'type': 'http_json',
            'url': 'https://state.example/v1/state',
            'json_path': 'ok',
            'expect': True,
        }])
        task['metadata']['env_assumptions'] = {'agent_url': 'http://127.0.0.1:9201'}
        result = self.run_validator(
            [task],
            ['--check-url-prefix', 'https://state.example'],
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_env_assumptions_must_be_object(self):
        task = base_task()
        task['metadata']['env_assumptions'] = []
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('env_assumptions is required', result.stdout)

    def test_trace_mode_fetch_is_rejected(self):
        task = base_task()
        task['exec']['trace']['mode'] = 'fetch'
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('fetch is not implemented', result.stdout)

    def test_trace_mode_inline_and_none_pass(self):
        for mode in ('auto', 'inline', 'none'):
            task = base_task()
            task['exec']['trace']['mode'] = mode
            result = self.run_validator([task])
            self.assertEqual(result.returncode, 0, f'{mode}: {result.stdout}')

    def test_sql_table_and_tool_must_be_in_scan(self):
        task = base_task(
            checks=[
                {
                    'id': 'db-1',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': (
                        "select count(*) from unknown_table where session_id='t1' "
                        "and tool='unknown_tool' and confirmed=1"
                    ),
                    'expect': 0,
                }
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / 'scan.json'
            scan_path.write_text(
                json.dumps(
                    {
                        'files': [
                            {'path': 'app.py', 'sha256': 'a' * 64, 'line_count': 1, 'excerpt': 'nothing relevant here'}
                        ],
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--scan', str(scan_path), '--no-verify-source'])
        self.assertEqual(result.returncode, 1)
        self.assertIn('not in the scanned excerpts', result.stdout)
        self.assertIn('not in the scanned sources', result.stdout)

    def test_http_json_head_is_rejected(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'http_json',
                    'url': 'http://127.0.0.1:9201/state',
                    'method': 'HEAD',
                    'json_path': 'ok',
                    'expect': True,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('http_json only supports GET', result.stdout)

    def test_boolean_expect_on_sqlite_is_rejected(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': "select confirmed from agent_audit_log where session_id='t1'",
                    'expect': True,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('expect must not be a boolean', result.stdout)

    def test_cancel_absence_check_does_not_require_cancel_turn(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': (
                        "select count(*) from agent_audit_log where session_id='t1' "
                        "and tool='cancel_confirmation'"
                    ),
                    'expect': 0,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_cancel_presence_check_still_requires_cancel_turn(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'sqlite',
                    'dsn': 'agent.db',
                    'query': (
                        "select tool from agent_audit_log where session_id='t1' "
                        "order by id desc limit 1"
                    ),
                    'expect': 'cancel_confirmation',
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('cancel user turn', result.stdout)

    def test_forbidden_fact_in_reference_answer_is_rejected(self):
        task = base_task(
            reference_answer='已退款 100 元。',
            expected_facts=['已退款 100 元'],
            forbidden_facts=['已退款'],
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('appears in reference_answer', result.stdout)

    def test_malformed_plan_difficulty_counts_fails_cleanly(self):
        task = base_task()
        task['metadata'].update({'plan_id': 'p1', 'difficulty': 'easy', 'expect_failure': False})
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(
                json.dumps(
                    {
                        'plan_id': 'p1',
                        'count': 1,
                        'approved_by_user': True,
                        'difficulty_counts': {'easy': '1', 'medium': 0, 'hard': 0},
                        'failure_count': 0,
                    }
                ),
                encoding='utf-8',
            )
            result = self.run_validator([task], ['--plan', str(plan_path)])
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('difficulty_counts must be non-negative integers', result.stdout)

    def test_userinfo_check_url_is_rejected(self):
        task = base_task(
            checks=[
                {
                    'id': 'chk',
                    'type': 'http_json',
                    'url': 'http://localhost:80@evil.com/state',
                    'json_path': 'ok',
                    'expect': True,
                }
            ]
        )
        result = self.run_validator([task])
        self.assertEqual(result.returncode, 1)
        self.assertIn('URL must use', result.stdout)


if __name__ == '__main__':
    unittest.main()
