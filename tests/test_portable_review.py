import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import review_runner as runner
import review_followups as followups

contract = runner.contract


def target():
    return {'repository': 'KleinPerkins/repo-platform', 'repository_id': 1472074383, 'pr': 2, 'pr_node_id': 'PR_2',
            'head_sha': 'a' * 40, 'base_sha': 'b' * 40, 'merge_base_sha': 'c' * 40,
            'diff_sha256': 'd' * 64, 'policy_sha256': 'e' * 64}


def finding(severity):
    return {'id': 'empty-input', 'path': 'calc.py', 'line': 2, 'severity': severity,
            'title': 'Handle empty input', 'trigger': 'Call calc with an empty list',
            'observed': 'The example prints an unexpected hint',
            'expected': 'The example prints the documented message',
            'consequence': 'The example is confusing', 'acceptance': 'Run the empty-input test'}


def report(severity=None, coverage='complete', resolutions=None):
    return {'coverage': coverage, 'summary': 'Inspected the patch',
            'findings': [finding(severity)] if severity else [], 'resolutions': resolutions or []}


def record(value, current=None):
    return {'schema': contract.SCHEMA, 'id': '1' * 32, 'tuple': current or target(), 'route': 'test',
            'started_at': contract.utc(), 'completed_at': contract.utc(), 'capture_sha256': 'b' * 64,
            'rubric_sha256': contract.digest(contract.RUBRIC.encode()), 'report': value,
            'p3': contract.pending_p3([], value)}


def comment(value, identity):
    stamp = contract.utc()
    return {'id': identity, 'created_at': stamp, 'updated_at': stamp,
            'user': {'id': runner.creation.OWNER_ID, 'type': 'User'},
            'body': contract.MARKER + contract.canonical(value).decode()}


class ReviewContractTests(unittest.TestCase):
    def test_shared_calibration(self):
        for scenario, data, expected in [
            ('clean', report(), 'pass'), ('style only', report(), 'pass'),
            ('minor', report('P3'), 'pass'), ('material', report('P2'), 'fail'),
            ('critical', report('P0'), 'fail'), ('high', report('P1'), 'fail'),
            ('missing context', report(coverage='incomplete'), 'incomplete')]:
            with self.subTest(scenario=scenario):
                self.assertEqual(contract.verdict(contract.validate_report(data)), expected)

    def test_p3_queue_survives_and_can_be_resolved_without_blocking(self):
        first = record(report('P3'))
        second = record(report(), dict(target(), head_sha='9' * 40))
        second['p3'] = first['p3']
        now = datetime.now(timezone.utc)
        chosen, _ = contract.choose_record([comment(first, 1), comment(second, 2)],
                                           second['tuple'], now, runner.creation.OWNER_ID)
        self.assertEqual(chosen['p3'], first['p3'])
        second['report']['resolutions'] = [{'id': 'empty-input', 'evidence': 'The example now matches the guide.'}]
        second['p3'] = []
        chosen, _ = contract.choose_record([comment(first, 1), comment(second, 2)],
                                           second['tuple'], now, runner.creation.OWNER_ID)
        self.assertEqual(chosen['p3'], [])

    def test_finding_must_stand_alone(self):
        data = report('P3')
        data['findings'][0]['acceptance'] = ''
        with self.assertRaises(contract.Invalid):
            contract.validate_report(data)

    def test_blockers_survive_switching_reviewers_and_revisions(self):
        first = record(report('P2'))
        current = dict(target(), head_sha='f' * 40)
        clear = record(report(), current)
        now = datetime.now(timezone.utc)
        with self.assertRaisesRegex(contract.Invalid, 'earlier blocking'):
            contract.choose_record([comment(first, 1), comment(clear, 2)], current, now,
                                   runner.creation.OWNER_ID)
        clear['report']['resolutions'] = [{'id': 'empty-input', 'evidence': 'The new branch handles empty input.'}]
        chosen, blockers = contract.choose_record([comment(first, 1), comment(clear, 2)], current,
                                                   datetime.now(timezone.utc), runner.creation.OWNER_ID)
        self.assertEqual(chosen, clear)
        self.assertEqual(blockers, [])

    def test_rejects_stale_and_untrusted_records(self):
        entry = comment(record(report('P3')), 5)
        with self.assertRaises(contract.Invalid):
            contract.choose_record([entry], dict(target(), base_sha='9' * 40),
                                   datetime.now(timezone.utc), runner.creation.OWNER_ID)
        entry['user']['id'] = 0
        with self.assertRaises(contract.Invalid):
            contract.choose_record([entry], target(), datetime.now(timezone.utc), runner.creation.OWNER_ID)


class ReviewRunnerTests(unittest.TestCase):
    def test_preflight_records_where_review_stopped_without_logging_inputs(self):
        api = Mock()
        user = {'id': runner.creation.OWNER_ID, 'type': 'User'}
        api.call.return_value = user
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(runner, 'target', return_value=({'user': user}, 'b' * 40)), \
                 patch.object(runner, 'freeze', side_effect=contract.Invalid('private fixture detail')), \
                 patch.object(runner, 'invoke') as invoke:
                with self.assertRaises(contract.Invalid):
                    runner.capture(api, root, root, runner.creation.REPOSITORY, 2, [], [])
            invoke.assert_not_called()
            log = (root / 'progress.jsonl').read_text()
            events = [json.loads(line) for line in log.splitlines()]
            self.assertEqual([event['stage'] for event in events], ['preflight_started', 'preflight_rejected'])
            self.assertEqual(events[-1]['reason'],
                             'Dev could not prepare the exact change and requested context. No reviewer was started.')
            self.assertNotIn('private fixture detail', log)

    def test_freeze_reads_repo_platform_policy_from_protected_base(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)

            def git(*args):
                return subprocess.check_output(
                    ['git', '-C', str(repo), '-c', 'user.name=Fixture',
                     '-c', 'user.email=fixture@example.invalid', *args]
                ).decode().strip()

            git('init', '--quiet', '--template=')
            git('remote', 'add', 'origin', 'https://github.com/KleinPerkins/repo-platform.git')
            (repo / '.github').mkdir()
            policy_path = repo / '.github/review-enrollments.json'
            policy = dict(repository_id=runner.creation.REPOSITORY_ID,
                          repository_names=[runner.creation.REPOSITORY], portable_review='staged')
            policy_path.write_text(json.dumps(policy))
            rules = repo / 'AGENTS.md'
            rules.write_text('Protected repo-platform review rules.\n')
            git('add', '.')
            git('commit', '--quiet', '-m', 'Stage portable review')
            staged = git('rev-parse', 'HEAD')
            policy['portable_review'] = 'v2'
            policy_bytes = json.dumps(policy).encode()
            policy_path.write_bytes(policy_bytes)
            git('add', '.')
            git('commit', '--quiet', '-m', 'Activate on the protected base')
            base = git('rev-parse', 'HEAD')
            rules.write_text('Untrusted candidate edit.\n')
            git('add', '.')
            git('commit', '--quiet', '-m', 'Propose a policy edit')
            head = git('rev-parse', 'HEAD')
            pr = {'number': 2, 'node_id': 'PR_2', 'head': {'sha': head}}
            with self.assertRaisesRegex(contract.Invalid, 'not active on the base'):
                runner.freeze(repo, runner.creation.REPOSITORY, pr, staged, [])
            frozen = runner.freeze(repo, runner.creation.REPOSITORY, pr, base, ['AGENTS.md'])
            self.assertEqual(frozen['tuple']['head_sha'], head)
            self.assertEqual(frozen['tuple']['base_sha'], base)
            self.assertEqual(frozen['tuple']['merge_base_sha'], base)
            self.assertEqual(frozen['tuple']['policy_sha256'], contract.digest(policy_bytes))
            self.assertEqual(frozen['trusted_policy'], 'Protected repo-platform review rules.\n')
            self.assertEqual(frozen['context']['AGENTS.md']['head'], 'Untrusted candidate edit.\n')
            self.assertIn('+Untrusted candidate edit.', frozen['untrusted_candidate_diff'])

    def test_command_dispatch_observes_process_and_returns_direct_report(self):
        source = """import json
import sys

assert 'packet' in json.load(sys.stdin)
print(sys.argv[1])
"""
        route = {'kind': 'agent', 'argv': [sys.executable, '-c', source, json.dumps(report('P3'))],
                 'timeout': 5}
        stages = []
        result, _ = runner.invoke(route, {}, contract.RUBRIC, stages.append)
        self.assertEqual(result, report('P3'))
        self.assertEqual(stages, ['process_started', 'report_returned'])

    def test_local_adapter_uses_loopback_and_requires_completed_output(self):
        route = {'kind': 'local', 'port': 5123, 'model': 'fixture', 'timeout': 5}
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = contract.canonical({'choices': [
            {'finish_reason': 'stop', 'message': {'content': json.dumps(report())}}]})
        opener = Mock()
        opener.open.return_value = response
        stages = []
        with patch.object(runner.urllib.request, 'build_opener', return_value=opener):
            self.assertEqual(runner.invoke(route, {}, contract.RUBRIC, stages.append)[0], report())
        self.assertEqual(opener.open.call_args.args[0].full_url, 'http://127.0.0.1:5123/v1/chat/completions')
        self.assertEqual(stages, ['local_request_started', 'service_acknowledged', 'report_returned'])
        sent = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(sent['response_format']['json_schema']['schema'], contract.REPORT_SCHEMA)

    def test_fallback_runs_on_transport_failure_only(self):
        current = target()
        owner = {'id': runner.creation.OWNER_ID, 'type': 'User'}
        api = Mock()
        api.call.side_effect = lambda method, path, payload=None: (
            {'body': payload['body'], 'user': owner} if method == 'POST' else owner)
        routes = [{'name': 'first', 'repository_id': current['repository_id']},
                  {'name': 'second', 'repository_id': current['repository_id']}]
        for attempts, expected, count in [
            ([OSError(), (report('P3'), b'fixture')], 'pass', 2),
            ([(report('P2'), b'fixture')], 'fail', 1),
            ([OSError(), OSError()], 'unavailable', 2)]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp,                     patch.object(runner, 'target', return_value=({'user': owner}, current['base_sha'])),                     patch.object(runner, 'freeze', return_value={'tuple': current}.copy()) as freeze,                     patch.object(runner, 'page_comments', return_value=[]),                     patch.object(runner, 'invoke', side_effect=attempts) as invoke:
                freeze.side_effect = lambda *args: {'tuple': current}
                self.assertEqual(runner.capture(api, Path(tmp), None, current['repository'], 2, routes, []),
                                 expected)
                self.assertEqual(invoke.call_count, count)


class AppReviewTests(unittest.TestCase):
    def test_protected_policy_selects_legacy_or_portable_review(self):
        app = followups.app
        current = target()
        head = current['head_sha']
        base = current['base_sha']
        merge = 'f' * 40
        reviewer = {'id': app.OWNER_ID, 'type': 'User'}
        repository = {'id': app.REPOSITORY_ID}
        pull = {'number': current['pr'], 'node_id': current['pr_node_id'],
                'state': 'open', 'merged': False, 'draft': False,
                'auto_merge': None, 'mergeable': True, 'mergeable_state': 'clean',
                'user': reviewer, 'head': {'repo': repository, 'sha': head},
                'base': {'ref': 'main', 'repo': repository, 'sha': base}}
        controls = dict(repository, default_branch='main', private=False,
                        allow_squash_merge=True, allow_merge_commit=False,
                        allow_rebase_merge=False, allow_auto_merge=True)
        passed = record(report('P3'), current)
        prefix = '/repos/' + app.REPOSITORY
        rows = {
            prefix + '/pulls/2': pull,
            prefix + '/git/ref/heads/main': {'object': {'sha': base}},
            prefix + '/rules/branches/main': [{'ruleset_id': 10}],
            prefix + '/git/ref/pull/2/merge': {'object': {'sha': merge}},
            prefix + '/git/commits/' + merge: {'parents': [{'sha': base}, {'sha': head}]},
        }
        for mode in (None, 'staged', 'v2'):
            with self.subTest(mode=mode):
                api = Mock()
                api.request.side_effect = rows.__getitem__
                api.pages.side_effect = [[], [comment(passed, 1)]]
                with patch.object(app, 'repository_snapshot', return_value=controls), \
                     patch.object(app, 'validate_controls'), \
                     patch.object(app, 'git_tuple', return_value=(current['merge_base_sha'], current['diff_sha256'])), \
                     patch.object(app, 'validate_ci', return_value=(7, 1)), \
                     patch.object(app, 'choose_origin', return_value={'legacy': 'origin'}) as legacy_origin, \
                     patch.object(app, 'choose_receipt', return_value={'legacy': 'receipt'}) as legacy_receipt:
                    policy = {} if mode is None else {'portable_review': mode}
                    proof = app.snapshot(api, current['pr'], policy, current['policy_sha256'],
                                         datetime.now(timezone.utc))
                self.assertEqual(proof['ci'], (7, 1))
                if mode != 'v2':
                    legacy_origin.assert_called_once()
                    legacy_receipt.assert_called_once()
                    self.assertEqual(proof['receipt'], {'legacy': 'receipt'})
                else:
                    legacy_origin.assert_not_called()
                    legacy_receipt.assert_not_called()
                    self.assertEqual(proof['tuple'], current)
                    self.assertEqual(proof['receipt'], passed)
                    self.assertEqual(proof['origin'], {'github_user_id': app.OWNER_ID,
                                                      'pr_node_id': pull['node_id']})

        api = Mock()
        api.request.return_value = dict(pull, user={'id': app.OWNER_ID + 1, 'type': 'User'})
        with patch.object(app, 'repository_snapshot', return_value=controls):
            with self.assertRaisesRegex(app.Rejected, 'author policy'):
                app.snapshot(api, current['pr'], {'portable_review': 'v2'},
                             current['policy_sha256'], datetime.now(timezone.utc))
        api.pages.assert_not_called()

    def test_app_normalizes_the_exact_approval_for_reconciliation(self):
        app = followups.app
        current = target()
        head = current['head_sha']
        body = contract.APPROVAL + 'b' * 64
        api = Mock()
        api.pages.return_value = [{
            'id': 7, 'commit_id': head, 'state': 'APPROVED', 'body': body,
            'user': {'id': app.BOT_ID, 'login': app.APP_SLUG + '[bot]', 'type': 'Bot'},
            'submitted_at': contract.utc(), 'node_id': 'PRR_7',
        }]
        self.assertEqual(app.existing_approval(api, current['pr'], head, body),
                         {'id': 7, 'commit_id': head, 'state': 'APPROVED'})
        self.assertIsNone(app.existing_approval(api, current['pr'], head, body + 'x'))


class P3IssuesTests(unittest.TestCase):
    def test_main_push_selects_a_squashed_pr_even_when_it_is_not_the_tip(self):
        before, merged, revision = 'c' * 40, 'd' * 40, 'e' * 40
        event = {'ref': 'refs/heads/main', 'deleted': False, 'before': before, 'after': revision}
        matching = {'number': 2, 'merged_at': 'now', 'merge_commit_sha': merged,
                    'base': {'ref': 'main'}}
        api = Mock()
        api.pages.side_effect = [
            [{'sha': merged}, {'sha': revision}],
            [matching, matching, dict(matching, number=3, merged_at=None),
             dict(matching, number=4, base={'ref': 'other'})],
            [dict(matching, number=5)],
        ]
        self.assertEqual(followups.pushed_merge_numbers(api, event, revision), [2])
        prefix = '/repos/' + followups.app.REPOSITORY
        self.assertEqual(api.pages.call_args_list[0].args, (prefix + f'/compare/{before}...{revision}',))
        self.assertEqual(api.pages.call_args_list[0].kwargs, {'key': 'commits'})
        self.assertEqual([call.args[0] for call in api.pages.call_args_list[1:]],
                         [prefix + f'/commits/{merged}/pulls', prefix + f'/commits/{revision}/pulls'])

    def test_push_rejects_unbound_refs_and_revisions(self):
        revision = 'e' * 40
        event = {'ref': 'refs/heads/main', 'deleted': False, 'before': 'd' * 40, 'after': revision}
        api = Mock()
        for invalid in (dict(event, ref='refs/heads/other'), dict(event, deleted=True),
                        dict(event, after='f' * 40), dict(event, before='0' * 40)):
            with self.subTest(event=invalid), self.assertRaises(followups.contract.Invalid):
                followups.pushed_merge_numbers(api, invalid, revision)
        api.pages.assert_not_called()

    def test_app_approved_followup_uses_the_rubric_at_approval(self):
        app = followups.app
        approved = record(report('P3'), dict(target(), repository=app.REPOSITORY))
        approved['rubric_sha256'] = contract.digest(b'previous rubric')
        entry = comment(approved, 1)
        approved_at = contract.utc()
        merge_sha = 'f' * 40
        pull = {'number': 2, 'node_id': 'PR_2', 'head': {'sha': 'a' * 40},
                'merged': True, 'merged_at': approved_at, 'merged_by': {'id': app.BOT_ID},
                'merge_commit_sha': merge_sha}
        approval = {'id': 2, 'state': 'APPROVED', 'user': {'id': app.BOT_ID},
                    'commit_id': 'a' * 40, 'submitted_at': approved_at,
                    'body': contract.APPROVAL + contract.digest(contract.canonical(approved))}
        api = Mock()
        api.request.return_value = {'sha': merge_sha, 'parents': [{'sha': 'b' * 40}]}
        api.pages.side_effect = [[approval], [entry]]
        self.assertEqual(followups.approved_record(api, '/repos/' + app.REPOSITORY, pull), approved)

    def test_issue_is_actionable_and_retries_deduplicate_closed_issues(self):
        api = Mock()
        api.request.side_effect = [{'number': 2}, {'number': 42}, {'number': 2}]
        approved = record(report('P3'))
        with patch.object(followups, 'approved_record', return_value=approved),                 patch.object(followups, 'permalink', return_value='https://example.invalid/blob/a/calc.py#L2'):
            api.pages.return_value = []
            self.assertEqual(followups.file_issues(api, 2), 1)
            body = api.request.call_args.args[2]['body']
            self.assertIn('Run the empty-input test', body)
            self.assertIn('When it happens', body)
            self.assertIn('calc.py#L2', body)
            api.pages.return_value = [{'body': body, 'state': 'closed'}]
            self.assertEqual(followups.file_issues(api, 2), 0)


if __name__ == '__main__':
    unittest.main()
