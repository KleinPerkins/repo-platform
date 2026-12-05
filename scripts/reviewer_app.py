#!/usr/bin/env python3
"""Trusted-default-branch G1 gate. Candidate Git objects are data, never executed.

Q16 trusts enrolled local capture operationally; receipts are not anti-forgery
attestations against a principal holding the same local/GitHub privileges.
"""
from __future__ import annotations
import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

REPOSITORY = 'KleinPerkins/repo-platform'
REPOSITORY_ID = 1472074383
APP_ID = 4217367
APP_SLUG = 'chaos-scheduler-automerge'
BOT_ID = 299927791
CI_JOBS = ('adoption', 'recovery', 'ci-required')
OWNER_ID = 49759187
CI_APP_ID = 15368
MARKER = '<!-- g1-review-receipt:v1 -->\n'
ORIGIN_MARKER = '<!-- g1-pr-origin:v1 -->\n'
MAX_RECEIPT = 60000
MAX_DIFF = 5000000
MERGE_SETTINGS_QUERY = ('query CanaryMergeSettings { repository(owner:"KleinPerkins",'
    'name:"repo-platform") { databaseId nameWithOwner mergeCommitAllowed '
    'rebaseMergeAllowed squashMergeAllowed autoMergeAllowed } }')
ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('review_contract', Path(__file__).with_name('review_contract.py'))
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)

class Rejected(RuntimeError):
    pass

def require(condition, message):
    if not condition:
        raise Rejected(message)

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()

def digest(value):
    return hashlib.sha256(value).hexdigest()

def timestamp(value):
    result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(result.tzinfo is not None, 'timestamp has no timezone')
    return result

class API:
    def __init__(self, token, writable=False):
        require(bool(token), 'missing API credential')
        self.token, self.writable = token, writable
    def request(self, path, method='GET', data=None):
        # A fixed, argument-free GraphQL query is read-only despite HTTP POST.
        fixed_read = path == '/graphql' and method == 'POST' and data == {'query': MERGE_SETTINGS_QUERY}
        require(method == 'GET' or self.writable or fixed_read, 'read-only API cannot mutate')
        require(path.startswith('/') and not path.startswith('//'), 'invalid API path')
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request('https://api.github.com' + path, headers=headers,
                                     method=method, data=None if data is None else canonical(data))
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                raw = response.read(8000001)
                require(len(raw) <= 8000000, 'API response exceeds bound')
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raise Rejected('GitHub API refused request: HTTP ' + str(error.code)) from None
    def job_log(self, job_id):
        require(type(job_id) is int and job_id > 0, 'invalid log job ID')
        class LogRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                require(urllib.parse.urlsplit(newurl).scheme == 'https', 'unsafe log redirect')
                redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
                if redirected is not None:
                    redirected.remove_header('Authorization')
                return redirected
        request = urllib.request.Request('https://api.github.com/repos/' + REPOSITORY +
            '/actions/jobs/' + str(job_id) + '/logs', headers={
                'Authorization': 'Bearer ' + self.token, 'Accept': 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.build_opener(LogRedirect()).open(request, timeout=30) as response:
                raw = response.read(8000001)
                require(len(raw) <= 8000000, 'aggregate log exceeds bound')
                return raw.decode('utf-8')
        except urllib.error.HTTPError as error:
            raise Rejected('aggregate log unavailable: HTTP ' + str(error.code)) from None
    def pages(self, path, key=None):
        rows = []
        for page in range(1, 101):
            data = self.request(path + ('&' if '?' in path else '?') + f'per_page=100&page={page}')
            batch = data[key] if key else data
            require(isinstance(batch, list), 'invalid pagination payload')
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise Rejected('pagination bound exhausted')

def repository_snapshot(api):
    repo = api.request('/repos/' + REPOSITORY)
    result = api.request('/graphql', 'POST', {'query': MERGE_SETTINGS_QUERY})
    require(isinstance(result, dict) and not result.get('errors'), 'merge settings query failed')
    data = result.get('data')
    require(isinstance(data, dict) and isinstance(data.get('repository'), dict), 'merge settings unavailable')
    settings = data['repository']
    require(settings.get('databaseId') == REPOSITORY_ID and settings.get('nameWithOwner') == REPOSITORY,
            'merge settings repository mismatch')
    fields = {'allow_squash_merge': 'squashMergeAllowed', 'allow_merge_commit': 'mergeCommitAllowed',
              'allow_rebase_merge': 'rebaseMergeAllowed', 'allow_auto_merge': 'autoMergeAllowed'}
    # GitHub omits these REST fields for read-only credentials. GraphQL exposes
    # the same current repository settings without broader credential permissions.
    for rest, graphql in fields.items():
        value = settings.get(graphql)
        require(type(value) is bool, 'missing/invalid merge setting')
        require(rest not in repo or repo[rest] is value, 'merge settings changed between reads')
        repo[rest] = value
    return repo

def validate_controls(repo, rules, rulesets, *, require_legacy=False, require_successor_only=False):
    require(repo['id'] == REPOSITORY_ID and repo['full_name'] == REPOSITORY, 'repository mismatch')
    require(repo['default_branch'] == 'main' and not repo.get('archived') and not repo.get('private'), 'repository posture')
    require(repo.get('allow_squash_merge') is True and repo.get('allow_merge_commit') is False
            and repo.get('allow_rebase_merge') is False and repo.get('allow_auto_merge') is True, 'merge methods')
    by_type = {}
    for rule in rules:
        by_type.setdefault(rule['type'], []).append(rule.get('parameters', {}))
    required = by_type.get('required_status_checks', [])
    require(not require_legacy, 'legacy bootstrap stage is not supported by the successor')
    require(not any(c.get('integration_id') == 4274739
                    or str(c.get('context', '')).startswith('pr-automation /')
                    for r in required for c in r.get('required_status_checks', [])),
            'successor rejects retired controller blockers')
    require(any(r.get('strict_required_status_checks_policy') is True and
                any(c.get('context') == 'ci-required' and c.get('integration_id') == CI_APP_ID
                    for c in r.get('required_status_checks', [])) for r in required), 'strict CI15368 required')
    reviews = by_type.get('pull_request', [])
    require(len(reviews) == 1, 'one unambiguous pull-request rule required')
    require(all(type(r.get('required_approving_review_count')) is int
                and r['required_approving_review_count'] == 1 and r.get('dismiss_stale_reviews_on_push') is True
                and r.get('required_review_thread_resolution') is True and r.get('allowed_merge_methods') == ['squash']
                for r in reviews), 'review controls missing')
    require(all(name in by_type for name in ('required_linear_history', 'deletion', 'non_fast_forward')), 'history protection missing')
    # Preserve distinct owner/admin history-only and PR-only exceptions. App-scoped reads
    # may redact bypass_actors; absence is unknown, never evidence of emptiness.
    source_ids = {r['ruleset_id'] for r in rules}
    require(source_ids and source_ids <= {r['id'] for r in rulesets}, 'rule source unavailable')
    for rule in rulesets:
        if rule['id'] in source_ids:
            require(rule.get('enforcement') == 'active', 'protection enforcement gap')
            if 'bypass_actors' in rule:
                effective_types = {r['type'] for r in rules if r['ruleset_id'] == rule['id']}
                declared_types = {r['type'] for r in rule.get('rules', [])}
                history_only = effective_types == declared_types == {'deletion', 'non_fast_forward'}
                allowed = {'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'always' if history_only else 'pull_request'}
                require(rule['bypass_actors'] == [allowed],
                        'owner bypass exception changed')

def validate_receipt(receipt, producer, current, policy_hash, now):
    fields = {'schema','capture_id','trust_model','tuple','reviewer_enrollment_id','reviewer_origin_account',
              'workspace_binding','instructions_sha256','runtime','started_at','completed_at','review','report_sha256'}
    require(isinstance(receipt, dict) and set(receipt) == fields, 'closed receipt schema mismatch')
    require(all(isinstance(receipt[k], str) and receipt[k] for k in fields-{'tuple','runtime','review'}), 'receipt field type')
    require(re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', receipt['capture_id']) is not None,
            'capture identifier missing/malformed')
    require(receipt.get('schema') == 'g1-local-review/v1' and receipt.get('trust_model') == 'q16-operational-local', 'receipt schema/trust')
    require(receipt.get('reviewer_enrollment_id') == producer['id'] and producer.get('enabled') is True, 'producer not enrolled')
    require(receipt['tuple'] == dict(current, origin_account=producer['origin_account']), 'receipt tuple drift')
    require(current['policy_sha256'] == policy_hash, 'policy drift')
    require(receipt.get('reviewer_origin_account') == producer['origin_account'], 'review origin mismatch')
    require(receipt.get('workspace_binding') == 'owner-declared-enrollment', 'workspace binding missing')
    require(receipt.get('instructions_sha256') == producer['instructions_sha256'], 'review instruction drift')
    runtime = receipt['runtime']
    runtime_fields = {'cli_version','credential_store','thread_id','turn_id','status','event_stream_sha256','startup_notice_sha256'}
    require(isinstance(runtime, dict) and set(runtime) == runtime_fields, 'closed runtime schema mismatch')
    require(runtime['turn_id'] is None and all(isinstance(runtime[k], str) and runtime[k]
            for k in runtime_fields-{'turn_id','startup_notice_sha256'}), 'runtime field type')
    require(runtime.get('status') == 'completed' and isinstance(runtime.get('thread_id'), str)
            and len(runtime['thread_id']) >= 8 and runtime.get('cli_version') == producer['cli_version']
            and runtime.get('credential_store') == producer['credential_store'], 'review runtime incomplete')
    require(re.fullmatch('[0-9a-f]{64}', runtime.get('event_stream_sha256', '')) is not None, 'missing direct capture digest')
    notices = runtime.get('startup_notice_sha256', [])
    require('startup_notices' not in runtime, 'public receipt contains raw runtime notices')
    allowed_notices = producer.get('allowed_startup_notice_sha256', [])
    require(isinstance(notices, list) and isinstance(allowed_notices, list)
            and all(isinstance(n, str) and re.fullmatch('[0-9a-f]{64}', n) and n in allowed_notices for n in notices), 'unqualified runtime notice')
    started, completed = timestamp(receipt['started_at']), timestamp(receipt['completed_at'])
    require(started <= completed <= now and now - started <= dt.timedelta(hours=24), 'stale/future review')
    review = receipt['review']
    require(isinstance(review, dict) and set(review) == {'verdict','coverage','summary','findings','unresolved_findings'},
            'closed review schema mismatch')
    require(review.get('verdict') == 'pass' and review.get('coverage') == 'complete'
            and review.get('findings') == [] and review.get('unresolved_findings') == []
            and isinstance(review.get('summary'), str) and review['summary'].strip(), 'review incomplete or findings')
    require(receipt.get('report_sha256') == digest(canonical(review)), 'report digest mismatch')

def choose_origin(comments, enrollments, pr, now):
    # Creation evidence is captured by the trusted adapter around the create API,
    # independently of any later review. A review never selects the PR origin.
    records = []
    for comment in comments:
        body = comment.get('body', '')
        if not body.startswith(ORIGIN_MARKER):
            continue
        sender = comment.get('user', {})
        if sender.get('id') != OWNER_ID or sender.get('type') != 'User':
            continue
        require(len(body.encode()) <= MAX_RECEIPT, 'origin exceeds bound')
        require(comment['created_at'] == comment['updated_at'], 'edited creation binding')
        try:
            record = json.loads(body[len(ORIGIN_MARKER):])
        except ValueError:
            raise Rejected('invalid origin JSON') from None
        records.append((comment, record))
    require(len(records) == 1, 'exactly one independent creation binding required')
    comment, origin = records[0]
    fields = {'schema','trust_model','creation_id','repository','repository_id','pull_request',
              'pull_request_node_id','github_user_id','origin_account','creator_enrollment_id',
              'workspace_binding','initial_head_sha','initial_base_sha','pr_created_at','started_at',
              'completed_at','runtime','creation_adapter_sha256','capture_adapter_sha256'}
    require(isinstance(origin, dict) and set(origin) == fields, 'closed creation binding schema')
    numeric = {'repository_id','pull_request','github_user_id'}
    require(all(type(origin[k]) is int and origin[k] > 0 for k in numeric), 'creation identity type')
    require(all(isinstance(origin[k], str) and origin[k] for k in fields-numeric-{'runtime'}), 'creation field type')
    require(origin['schema'] == 'g1-pr-origin/v1' and origin['trust_model'] == 'q16-operational-local'
            and origin['workspace_binding'] == 'owner-declared-enrollment', 'creation trust model')
    require(re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', origin['creation_id']) is not None,
            'invalid creation nonce')
    require(origin['repository'] == REPOSITORY and origin['repository_id'] == REPOSITORY_ID
            and origin['pull_request'] == pr['number'] and origin['pull_request_node_id'] == pr['node_id']
            and origin['github_user_id'] == OWNER_ID == pr['user']['id'] and pr['user']['type'] == 'User'
            and pr['head']['repo']['id'] == pr['base']['repo']['id'] == REPOSITORY_ID,
            'creation PR identity mismatch')
    require(origin['pr_created_at'] == pr['created_at'], 'creation server timestamp mismatch')
    nonces = re.findall(r'<!-- g1-pr-creation:([^>]+) -->', pr.get('body') or '')
    require(nonces == [origin['creation_id']], 'PR creation nonce missing or conflicting')
    require(all(re.fullmatch('[0-9a-f]{40}', origin[k]) for k in ('initial_head_sha','initial_base_sha')),
            'creation revision missing')
    producers = [p for p in enrollments['producers'] if p.get('id') == origin['creator_enrollment_id']]
    require(len(producers) == 1, 'unknown or duplicate creation producer')
    producer = producers[0]
    require(producer.get('enabled') is True and producer.get('github_user_id') == OWNER_ID
            and producer.get('origin_account') == origin['origin_account'], 'creation enrollment mismatch')
    for key in ('creation_adapter_sha256','capture_adapter_sha256'):
        require(re.fullmatch('[0-9a-f]{64}', origin[key]) is not None and origin[key] == producer.get(key),
                'unqualified creation adapter')
    runtime = origin['runtime']
    require(isinstance(runtime, dict) and set(runtime) == {'cli_version','credential_store','account_checked_before','account_checked_after'}
            and runtime['cli_version'] == producer.get('cli_version') and runtime['credential_store'] == producer.get('credential_store')
            and runtime['account_checked_before'] is True and runtime['account_checked_after'] is True,
            'incomplete account-bound creation')
    started, created, completed, posted = map(timestamp, [origin['started_at'], origin['pr_created_at'], origin['completed_at'], comment['created_at']])
    # GitHub server timestamps have second precision; local timestamps may not.
    slack = dt.timedelta(seconds=1)
    require(started <= created + slack and created <= completed <= posted + slack
            and started <= completed <= now and posted <= now
            and posted - started <= dt.timedelta(minutes=10), 'creation operation timing invalid')
    return origin

def choose_receipt(comments, enrollments, current, policy_hash, now, origin):
    producers = {p['id']: p for p in enrollments['producers']}
    eligible = []
    for comment in comments:
        body = comment.get('body', '')
        if not body.startswith(MARKER):
            continue
        # Unknown senders cannot bind or refresh origin.
        sender = comment.get('user', {})
        if sender.get('id') != OWNER_ID or sender.get('type') != 'User':
            continue
        require(len(body.encode()) <= MAX_RECEIPT, 'receipt exceeds bound')
        require(comment['created_at'] == comment['updated_at'], 'edited receipt cannot establish origin')
        try:
            receipt = json.loads(body[len(MARKER):])
        except ValueError:
            raise Rejected('invalid receipt JSON') from None
        producer = producers.get(receipt.get('reviewer_enrollment_id'))
        require(producer is not None and producer.get('github_user_id') == sender['id'], 'unknown receipt producer')
        require(producer.get('enabled') is True, 'disabled producer')
        require(receipt['tuple']['repository_id'] == REPOSITORY_ID and receipt['tuple']['repository'] == REPOSITORY,
                'binding repository mismatch')
        require(receipt['tuple']['origin_account'] == producer['origin_account'] and
                receipt.get('reviewer_origin_account') == producer['origin_account'], 'binding origin mismatch')
        eligible.append((comment['id'], receipt, producer))
    require(bool(eligible), 'no authenticated enrolled receipt')
    eligible.sort(key=lambda item: item[0])
    require(all(r['tuple']['origin_account'] == origin['origin_account'] for _, r, _ in eligible), 'frozen PR origin mismatch')
    _, receipt, producer = eligible[-1]
    validate_receipt(receipt, producer, current, policy_hash, now)
    return receipt

def bounded_merge_base(command, base, head):
    for depth in (256, 512, 1024, 2048, 4096):
        command('fetch', '--no-tags', '--no-recurse-submodules', '--depth='+str(depth),
                'https://github.com/' + REPOSITORY + '.git', base, head)
        value = command('merge-base', base, head, no_common_base_ok=True)
        if value is not None:
            merge_base = value.decode().strip()
            require(re.fullmatch('[0-9a-f]{40}', merge_base) is not None, 'invalid merge base')
            return merge_base
    raise Rejected('common ancestry exceeds bounded review route')

def git_tuple(head, base, token):
    for sha in (head, base):
        require(re.fullmatch('[0-9a-f]{40}', sha) is not None, 'invalid Git object')
    with tempfile.TemporaryDirectory(prefix='g1-objects-') as temporary:
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_ATTR_NOSYSTEM': '1',
               'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader',
               'GIT_CONFIG_VALUE_0': 'AUTHORIZATION: basic ' + base64.b64encode(('x-access-token:' + token).encode()).decode()}
        def command(*args, no_common_base_ok=False):
            with tempfile.TemporaryFile() as output:
                # Bound downloaded packs/output and CPU; no checkout, hooks, filters,
                # submodules, external diff, textconv, or inherited credential helpers.
                def limits():
                    import resource
                    resource.setrlimit(resource.RLIMIT_FSIZE, (32000000, 32000000))
                    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
                result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'credential.helper=',
                    '-c', 'protocol.file.allow=never', '-c', 'core.attributesFile=/dev/null', *args], cwd=temporary,
                    env=env, stdout=output, stderr=subprocess.DEVNULL, timeout=60, preexec_fn=limits)
                if no_common_base_ok and result.returncode == 1:
                    return None
                require(result.returncode == 0, 'isolated Git data inspection failed')
                output.seek(0)
                data = output.read(MAX_DIFF + 1)
                require(len(data) <= MAX_DIFF, 'diff/output exceeds bound')
                return data
        command('init', '--bare', '.')
        merge_base = bounded_merge_base(command, base, head)
        patch = command('-c', 'color.ui=false', 'diff', '--no-ext-diff', '--no-textconv', '--binary', base+'...'+head, '--')
        return merge_base, digest(patch)

def validate_ci_log(log, pr, merge_sha, run, contract_hash):
    marker = 'DEV_CI_AGGREGATE_V1 '
    receipts = []
    for line in log.splitlines():
        # Job log API prefixes each emitted line with an RFC3339 UTC timestamp.
        line = re.sub(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ', '', line)
        if line.startswith(marker):
            try:
                receipts.append(json.loads(line[len(marker):]))
            except ValueError:
                raise Rejected('malformed aggregate receipt') from None
    require(len(receipts) == 1, 'aggregate receipt missing/duplicated')
    ref = f"refs/pull/{pr['number']}/merge" if pr is not None else 'refs/heads/main'
    event = 'pull_request' if pr is not None else run.get('event')
    require(event in (('pull_request',) if pr is not None else ('push', 'workflow_dispatch'))
            and run.get('event') == event, 'CI event is not valid for target')
    expected = {'repository': REPOSITORY, 'repository_id': str(REPOSITORY_ID), 'event': event,
        'revision': merge_sha, 'workflow_sha': merge_sha, 'run_id': str(run['id']),
        'run_attempt': str(run['run_attempt']), 'ref': ref, 'head_sha': pr['head']['sha'] if pr is not None else '',
        'base_sha': pr['base']['sha'] if pr is not None else '', 'workflow_ref': REPOSITORY + '/.github/workflows/ci.yml@' + ref,
        'workflow': 'CI'}
    require(receipts[0] == {'schema': 'dev-ci-aggregate/v1', 'identity': expected, 'result': 'success', 'contract_sha256': contract_hash},
            'tested CI revision/base/head/run drift')

def validate_ci(api, prefix, pr, merge_sha):
    workflow = api.request(prefix + '/actions/workflows/ci.yml')
    require(workflow['path'] == '.github/workflows/ci.yml' and workflow['state'] == 'active', 'CI workflow identity')
    runs = api.pages(prefix + '/actions/workflows/' + str(workflow['id']) + '/runs?event=pull_request&head_sha=' + pr['head']['sha'], 'workflow_runs')
    runs = [r for r in runs if any(p['number'] == pr['number'] for p in r.get('pull_requests', []))]
    require(bool(runs), 'no CI run for PR')
    run = max(runs, key=lambda r: (r['id'], r.get('run_attempt', 1)))
    require(run.get('status') == 'completed' and run.get('conclusion') == 'success' and run.get('event') == 'pull_request'
            and run.get('head_sha') == pr['head']['sha'] and run['repository']['id'] == REPOSITORY_ID
            and run['head_repository']['id'] == REPOSITORY_ID, 'CI run not current successful origin')
    bindings = [p for p in run['pull_requests'] if p['number'] == pr['number']]
    require(len(bindings) == 1 and bindings[0]['head']['sha'] == pr['head']['sha']
            and bindings[0]['base']['sha'] == pr['base']['sha'], 'CI base/head drift')
    validate_ci_jobs(api, prefix, pr, merge_sha, run)
    return run['id'], run['run_attempt']

def ci_contract_hash(api, prefix, revision):
    values = []
    for path in ('.github/ci-contract.json', '.github/test-shards.json'):
        row = api.request(prefix + '/contents/' + path + '?ref=' + revision)
        require(row.get('type') == 'file' and row.get('encoding') == 'base64', 'CI contract content missing')
        try: raw = base64.b64decode(''.join(row['content'].split()), validate=True)
        except (ValueError, TypeError): raise Rejected('invalid CI contract encoding') from None
        require(0 < len(raw) <= 1000000, 'CI contract size bound')
        values.append(raw)
    return digest(values[0] + b'\0' + values[1])

def validate_ci_jobs(api, prefix, pr, merge_sha, run):
    jobs = api.pages(prefix + f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", 'jobs')
    require(len(jobs) == len(CI_JOBS) and {j.get('name') for j in jobs} == set(CI_JOBS), 'extra or missing CI job')
    for name in CI_JOBS:
        matching = [j for j in jobs if j['name'] == name]
        require(len(matching) == 1, 'missing/duplicate CI job ' + name)
        job = matching[0]
        require(job['status'] == 'completed' and job['conclusion'] == 'success' and job['run_id'] == run['id'], 'failed/skipped CI shard')
        check_id = job['check_run_url'].rsplit('/', 1)[-1]
        require(check_id.isdecimal(), 'invalid check ID')
        check = api.request(prefix + '/check-runs/' + check_id)
        require(check['app']['id'] == CI_APP_ID and check['name'] == name and check['status'] == 'completed'
                and check['conclusion'] == 'success' and check['head_sha'] in ((pr['head']['sha'], merge_sha) if pr is not None else (merge_sha,))
                and check['check_suite']['id'] == run['check_suite_id'], 'wrong CI producer/suite')
        if name == 'ci-required':
            validate_ci_log(api.job_log(job['id']), pr, merge_sha, run, ci_contract_hash(api, prefix, merge_sha))

def require_unarmed(pr):
    # This read observes current state; it cannot atomically exclude another
    # actor arming native auto-merge before a later approval. It does not by
    # itself establish an App-only delivery authority guarantee.
    require('auto_merge' in pr and pr['auto_merge'] is None,
            'existing or unknown native auto-merge request; read-only reconciliation required')


def snapshot(api, number, policy, policy_hash, now, *, require_successor_only=False):
    prefix = '/repos/' + REPOSITORY
    repo = repository_snapshot(api)
    pr = api.request(prefix + '/pulls/' + str(number))
    require(pr['state'] == 'open' and not pr['draft'] and not pr.get('merged'), 'PR is not open ready')
    require_unarmed(pr)
    # Both review modes require the repository's authorized GitHub author.
    require(pr['user']['id'] == OWNER_ID and pr['user']['type'] == 'User', 'author policy')
    require(pr['head']['repo']['id'] == REPOSITORY_ID and pr['base']['repo']['id'] == REPOSITORY_ID
            and pr['base']['ref'] == 'main', 'fork/base repository mismatch')
    base = api.request(prefix + '/git/ref/heads/main')['object']['sha']
    require(base == pr['base']['sha'], 'base moved')
    require(pr.get('mergeable') is True and pr.get('mergeable_state') in ('clean', 'blocked'), 'mergeability unknown/conflicting')
    rules = api.request(prefix + '/rules/branches/main')
    summaries = api.pages(prefix + '/rulesets?includes_parents=true')
    rulesets = [api.request(prefix + '/rulesets/' + str(s['id'])) for s in summaries]
    validate_controls(repo, rules, rulesets, require_successor_only=require_successor_only)
    merge_sha = api.request(prefix + f'/git/ref/pull/{number}/merge')['object']['sha']
    merge = api.request(prefix + '/git/commits/' + merge_sha)
    require([p['sha'] for p in merge['parents']] == [base, pr['head']['sha']], 'synthetic merge tuple drift')
    merge_base, diff_hash = git_tuple(pr['head']['sha'], base, api.token)
    current = {'repository': REPOSITORY, 'repository_id': REPOSITORY_ID, 'head_sha': pr['head']['sha'],
               'base_sha': base, 'merge_base_sha': merge_base, 'diff_sha256': diff_hash, 'policy_sha256': policy_hash}
    comments = api.pages(prefix + f'/issues/{number}/comments')
    if policy.get('portable_review') == 'v2':
        current.update(pr=pr['number'], pr_node_id=pr['node_id'])
        origin = {'github_user_id': pr['user']['id'], 'pr_node_id': pr['node_id']}
        receipt, _ = contract.choose_record(comments, current, now, OWNER_ID)
    else:
        origin = choose_origin(comments, policy, pr, now)
        receipt = choose_receipt(comments, policy, current, policy_hash, now, origin)
    ci = validate_ci(api, prefix, pr, merge_sha)
    return {'tuple': current, 'origin': origin, 'receipt': receipt, 'ci': ci, 'merge_sha': merge_sha,
            'node_id': pr['node_id'], 'contributing_rulesets': sorted({r['ruleset_id'] for r in rules}), 'bypass_visibility': {str(r['id']): ('visible' if 'bypass_actors' in r else 'redacted-or-unavailable') for r in rulesets}, 'controls_sha256': digest(canonical([{k: repo[k] for k in ('id', 'default_branch', 'private', 'allow_squash_merge', 'allow_merge_commit', 'allow_rebase_merge', 'allow_auto_merge')}, rules, rulesets]))}

def controls_snapshot(api, *, require_legacy=False, require_successor_only=False,
                      require_app_non_bypass=False):
    prefix = '/repos/' + REPOSITORY
    repo = repository_snapshot(api)
    rules = api.request(prefix + '/rules/branches/main')
    summaries = api.pages(prefix + '/rulesets?includes_parents=true')
    rulesets = [api.request(prefix + '/rulesets/' + str(s['id'])) for s in summaries]
    validate_controls(repo, rules, rulesets, require_legacy=require_legacy,
                      require_successor_only=require_successor_only)
    result = {'controls_sha256': digest(canonical([repo, rules, rulesets])),
              'contributing_rulesets': sorted({r['ruleset_id'] for r in rules}),
              'bypass_visibility': {str(r['id']): ('visible' if 'bypass_actors' in r else 'redacted-or-unavailable') for r in rulesets}}
    if require_app_non_bypass:
        result['app_non_bypass'] = app_non_bypass(rules, rulesets)
    return result

def validate_app_identity(read_api, app_api, app_slug, installation_id):
    # Issuer proof is the trusted workflow's pinned create-token action with fixed
    # App4217367 input and its unmodified outputs, not public bot metadata alone.
    require(app_slug == APP_SLUG, 'wrong reviewer App slug')
    require(isinstance(installation_id, str) and installation_id.isdecimal()
            and int(installation_id) > 0, 'missing pinned-action installation identity')
    bot = read_api.request('/users/' + app_slug + '[bot]')
    require(bot.get('type') == 'Bot' and bot.get('login') == APP_SLUG + '[bot]'
            and bot.get('id') == BOT_ID, 'wrong reviewer bot identity')
    repositories = app_api.pages('/installation/repositories', 'repositories')
    require(len(repositories) == 1 and repositories[0].get('id') == REPOSITORY_ID
            and repositories[0].get('full_name') == REPOSITORY, 'App token is not repository scoped')
    return {'app_id': APP_ID, 'slug': app_slug, 'bot_id': BOT_ID, 'installation_id': installation_id,
            'repository_id': REPOSITORY_ID, 'issuer_proof': 'trusted-pinned-create-token-action'}

def qualify_app(read_api, app_api, trusted, app_slug, installation_id, *, stage='current'):
    require(not app_api.writable, 'qualification credential API must be read-only')
    require(stage == 'current', 'unknown qualification stage')
    prefix = '/repos/' + REPOSITORY
    require(read_api.request(prefix + '/git/ref/heads/main')['object']['sha'] == trusted, 'main moved before qualification')
    identity = validate_app_identity(read_api, app_api, app_slug, installation_id)
    options = {'require_successor_only': True, 'require_app_non_bypass': True}
    controls = controls_snapshot(app_api, **options)
    workflow = read_api.request(prefix + '/actions/workflows/ci.yml')
    require(workflow['path'] == '.github/workflows/ci.yml' and workflow['state'] == 'active', 'CI workflow identity')
    runs = read_api.pages(prefix + '/actions/workflows/' + str(workflow['id']) + '/runs?branch=main&head_sha=' + trusted, 'workflow_runs')
    require(bool(runs), 'no current-main CI')
    run = max(runs, key=lambda r: (r['id'], r.get('run_attempt', 1)))
    require(run.get('status') == 'completed' and run.get('conclusion') == 'success' and run.get('event') in ('push', 'workflow_dispatch')
            and run.get('head_branch') == 'main' and run.get('head_sha') == trusted
            and run['repository']['id'] == REPOSITORY_ID and run['head_repository']['id'] == REPOSITORY_ID,
            'main CI not current successful origin')
    validate_ci_jobs(read_api, prefix, None, trusted, run)
    require(read_api.request(prefix + '/git/ref/heads/main')['object']['sha'] == trusted, 'main moved during qualification')
    require(controls_snapshot(app_api, **options) == controls, 'controls moved during qualification')
    return dict(status='qualified-app-read-only', qualification_stage=stage, revision=trusted, ci=[run['id'], run['run_attempt']],
                app=identity, mutated=False, **controls)

def mutation_result(result, operation, failure):
    # Keep diagnostics bounded and free of arbitrary API message/input text.
    require(isinstance(result, dict), failure)
    if result.get('errors'):
        errors = result['errors']
        kinds = sorted({e['type'] for e in errors if isinstance(e, dict)
                        and isinstance(e.get('type'), str)
                        and re.fullmatch(r'[A-Z_]{1,64}', e['type'])}) if isinstance(errors, list) else []
        raise Rejected(failure + ' (GraphQL error types: ' + ','.join(kinds[:10]) + ')')
    value = result
    for field in ('data', operation, 'pullRequest'):
        require(isinstance(value, dict) and isinstance(value.get(field), dict), failure)
        value = value[field]
    return value


def confirm_native_merge(read_api, number, proof, response):
    failure = 'native merge requires read-only reconciliation'
    commit = response.get('mergeCommit')
    require(response.get('id') == proof['node_id'] and response.get('merged') is True
            and isinstance(commit, dict) and isinstance(commit.get('oid'), str)
            and re.fullmatch(r'[0-9a-f]{40}', commit['oid']), failure)
    merged_sha = commit['oid']
    prefix = '/repos/' + REPOSITORY
    pr = read_api.request(prefix + f'/pulls/{number}')
    require(pr.get('merged') is True and pr.get('state') == 'closed'
            and pr.get('node_id') == proof['node_id'] and pr.get('number') == number
            and pr.get('head', {}).get('sha') == proof['tuple']['head_sha']
            and pr.get('base', {}).get('ref') == 'main'
            and pr.get('base', {}).get('repo', {}).get('id') == REPOSITORY_ID
            and pr.get('merge_commit_sha') == merged_sha
            and pr.get('merged_by', {}).get('id') == BOT_ID
            and pr.get('merged_by', {}).get('login') == APP_SLUG + '[bot]', failure)
    admitted = read_api.request(prefix + '/git/commits/' + merged_sha)
    tested = read_api.request(prefix + '/git/commits/' + proof['merge_sha'])
    require([p['sha'] for p in admitted['parents']] == [proof['tuple']['base_sha']]
            and admitted['tree']['sha'] == tested['tree']['sha'], failure)
    current_main = read_api.request(prefix + '/git/ref/heads/main')['object']['sha']
    if current_main != merged_sha:
        ancestry = read_api.request(prefix + '/compare/' + merged_sha + '...' + current_main)
        require(ancestry.get('merge_base_commit', {}).get('sha') == merged_sha, failure)
    return {'status': 'merged', 'head_sha': proof['tuple']['head_sha'], 'merged': True,
            'merge_sha': merged_sha, 'base_sha': proof['tuple']['base_sha']}


def existing_approval(api, number, head, body=None):
    # GitHub's current review records reconcile a prior successful approval whose
    # response was lost. Fresh admission below still binds today's complete tuple.
    rows = api.pages('/repos/' + REPOSITORY + f'/pulls/{number}/reviews')
    matches = [row for row in rows if row.get('user', {}).get('id') == BOT_ID
               and row.get('commit_id') == head and (body is None or row.get('body') == body)]
    if not matches:
        return None
    require(len(matches) == 1, 'multiple existing App reviews for this head; read-only reconciliation required')
    row = matches[0]
    require(row.get('user', {}).get('login') == APP_SLUG + '[bot]'
            and row.get('user', {}).get('type') == 'Bot'
            and type(row.get('id')) is int and row['id'] > 0
            and row.get('state') == 'APPROVED',
            'existing App review is not a single current approval; read-only reconciliation required')
    return {'id': row['id'], 'commit_id': head, 'state': 'APPROVED'}



def deliver(read_api, write_api, number, policy, policy_hash, now, app_slug, installation_id):
    require(policy.get('enabled') is True, 'App writes disabled by trusted enrollment policy')
    validate_app_identity(read_api, write_api, app_slug, installation_id)
    first = snapshot(read_api, number, policy, policy_hash, now, require_successor_only=True)
    # Re-read all mutable gates immediately before every write. Native strict
    # required checks and stale-approval dismissal arbitrate races after this read.
    require(snapshot(read_api, number, policy, policy_hash, now, require_successor_only=True) == first, 'admission drift before approval')
    head = first['tuple']['head_sha']
    require_unarmed(read_api.request('/repos/' + REPOSITORY + f'/pulls/{number}'))
    portable = policy.get('portable_review') == 'v2'
    review_body = (contract.APPROVAL + contract.digest(contract.canonical(first['receipt'])) if portable
                   else 'G1: completed enrolled local review and current CI/control gates verified. Q16 operational trust applies.')
    expected_body = review_body if portable else None
    prior = existing_approval(read_api, number, head, expected_body)
    # Use the actual validated writer credential for this caller-specific field.
    # CI_READ_TOKEN cannot prove whether the App itself can bypass native rules.
    app_controls = controls_snapshot(write_api, require_successor_only=True, require_app_non_bypass=True)
    require(app_controls['contributing_rulesets'] == first['contributing_rulesets'],
            'App contributing ruleset coverage differs from admitted controls')
    if prior is None:
        approval = write_api.request('/repos/' + REPOSITORY + f'/pulls/{number}/reviews', 'POST',
            {'event': 'APPROVE', 'commit_id': head, 'body': review_body})
        require(type(approval.get('id')) is int and approval['id'] > 0
                and approval['state'] == 'APPROVED' and approval['commit_id'] == head
                and approval['user']['login'] == app_slug + '[bot]' and approval['user']['id'] == BOT_ID
                and approval['user']['type'] == 'Bot', 'approval identity/result mismatch')
    require(snapshot(read_api, number, policy, policy_hash, now, require_successor_only=True) == first, 'admission drift after approval; auto-merge not armed')
    expected_approval = prior if prior is not None else {
        'id': approval['id'], 'commit_id': head, 'state': 'APPROVED'}
    require(existing_approval(read_api, number, head, expected_body) == expected_approval,
            'existing App approval changed; read-only reconciliation required')
    # Select the native operation from a fresh observed state, never from a failed
    # mutation. Like gh --auto, a ready PR uses native merge; a blocked PR is armed.
    prefix = '/repos/' + REPOSITORY
    latest = read_api.request(prefix + f'/pulls/{number}')
    require_unarmed(latest)
    require(latest.get('node_id') == first['node_id'] and latest.get('state') == 'open'
            and latest.get('merged') is False and latest.get('draft') is False
            and latest.get('head', {}).get('sha') == head
            and latest.get('base', {}).get('sha') == first['tuple']['base_sha']
            and latest.get('base', {}).get('ref') == 'main'
            and latest.get('head', {}).get('repo', {}).get('id') == REPOSITORY_ID
            and latest.get('base', {}).get('repo', {}).get('id') == REPOSITORY_ID
            and read_api.request(prefix + '/git/ref/heads/main')['object']['sha'] == first['tuple']['base_sha']
            and latest.get('mergeable') is True
            and latest.get('mergeable_state') in ('clean', 'blocked'), 'native delivery state drift')
    require(controls_snapshot(write_api, require_successor_only=True, require_app_non_bypass=True) == app_controls,
            'App controls changed before native delivery')
    require(existing_approval(read_api, number, head, expected_body) == expected_approval,
            'App approval changed before native delivery')
    # Both native operations atomically check the head, not the base. Native
    # strict checks still arbitrate subsequent base races; the App has no bypass.
    inputs = {'pullRequestId': first['node_id'], 'expectedHeadOid': head, 'mergeMethod': 'SQUASH'}
    if latest['mergeable_state'] == 'clean':
        result = write_api.request('/graphql', 'POST', {
            'query': 'mutation($input:MergePullRequestInput!){mergePullRequest(input:$input){pullRequest{id merged mergeCommit{oid}}}}',
            'variables': {'input': inputs}})
        response = mutation_result(result, 'mergePullRequest', 'native squash merge not confirmed')
        return confirm_native_merge(read_api, number, first, response)
    require(not portable, 'PR is blocked. Rerun App admission after the remaining GitHub gate clears.')
    result = write_api.request('/graphql', 'POST', {
        'query': 'mutation($input:EnablePullRequestAutoMergeInput!){enablePullRequestAutoMerge(input:$input){pullRequest{autoMergeRequest{mergeMethod enabledBy{login}}}}}',
        'variables': {'input': inputs}})
    response = mutation_result(result, 'enablePullRequestAutoMerge', 'native auto-merge not confirmed')
    confirmation = response.get('autoMergeRequest')
    if confirmation is not None:
        require(isinstance(confirmation, dict), 'native auto-merge not confirmed')
        actor = confirmation.get('enabledBy')
        require(confirmation.get('mergeMethod') == 'SQUASH'
                and isinstance(actor, dict) and actor.get('login') == app_slug + '[bot]',
                'native auto-merge not confirmed')
    observed = read_api.request(prefix + f'/pulls/{number}')
    # Native auto-merge can complete before either mutation or REST readback.
    # Reuse the exact actor/parent/tree/main confirmation without another write.
    if observed.get('merged') is True:
        return confirm_native_merge(read_api, number, first, {
            'id': observed.get('node_id'), 'merged': True,
            'mergeCommit': {'oid': observed.get('merge_commit_sha')}})
    require(isinstance(confirmation, dict), 'native auto-merge not confirmed')
    armed = observed.get('auto_merge')
    actor = armed.get('enabled_by') if isinstance(armed, dict) else None
    require(isinstance(armed, dict) and isinstance(actor, dict) and armed.get('merge_method') == 'squash'
            and actor.get('id') == BOT_ID
            and actor.get('type') == 'Bot'
            and actor.get('login') == app_slug + '[bot]'
            and observed.get('node_id') == first['node_id'] and observed.get('state') == 'open'
            and observed.get('merged') is False and observed.get('draft') is False
            and observed.get('head', {}).get('sha') == head
            and observed.get('base', {}).get('sha') == first['tuple']['base_sha'],
            'native auto-merge not confirmed; read-only reconciliation required')
    return {'status': 'armed', 'head_sha': head, 'merged': False}


NAME_PHASES = ('KleinPerkins/repo-platform',)
def bind_phase(api, hinted_name):
    global REPOSITORY, MERGE_SETTINGS_QUERY
    require(hinted_name in NAME_PHASES, 'unapproved repository name phase')
    observed = api.request('/repos/' + hinted_name)
    require(type(observed.get('id')) is int and observed['id'] == REPOSITORY_ID
            and observed.get('full_name') == hinted_name, 'repository phase/immutable identity mismatch')
    REPOSITORY = hinted_name
    MERGE_SETTINGS_QUERY = ('query DevMergeSettings { repository(owner:"KleinPerkins",name:"'
        + hinted_name.split('/')[1] + '") { databaseId nameWithOwner mergeCommitAllowed '
        'rebaseMergeAllowed squashMergeAllowed autoMergeAllowed } }')
    return hinted_name

def verify_event_phase(environment, name):
    path = environment.get('GITHUB_EVENT_PATH')
    require(isinstance(path, str) and path, 'event payload unavailable')
    raw = Path(path).read_bytes()
    require(len(raw) <= 8000000, 'event payload exceeds bound')
    event = json.loads(raw)
    repository = event.get('repository', {})
    require(type(repository.get('id')) is int and repository['id'] == REPOSITORY_ID
            and repository.get('full_name') == name and repository.get('name') == name.split('/')[1],
            'mixed event repository phase')
    return event

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pr', type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--write', action='store_true')
    mode.add_argument('--qualify-app', action='store_true')
    parser.add_argument('--qualification-stage', choices=('current',))
    args = parser.parse_args()
    require(args.qualify_app or args.qualification_stage is None, 'stage requires read-only App qualification')
    require(args.qualify_app or (args.pr is not None and args.pr > 0), 'invalid PR')
    read = API(os.environ.get('CI_READ_TOKEN'))
    bind_phase(read, os.environ.get('GITHUB_REPOSITORY'))
    require(os.environ.get('GITHUB_REPOSITORY_ID') == str(REPOSITORY_ID), 'wrong workflow repository ID')
    verify_event_phase(os.environ, REPOSITORY)
    trusted = os.environ.get('TRUSTED_WORKFLOW_SHA', '')
    require(re.fullmatch('[0-9a-f]{40}', trusted) is not None, 'missing trusted workflow revision')
    require(subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() == trusted, 'untrusted checkout')
    # Only the checkout from protected main selects admission policy for a PR.
    policy_bytes = (ROOT / '.github/review-enrollments.json').read_bytes()
    policy = json.loads(policy_bytes)
    require(policy.get('repository_names') == list(NAME_PHASES), 'closed policy name phases differ')
    require(policy.get('portable_review') in (None, 'staged', 'v2'), 'invalid review policy mode')
    require(policy.get('schema') == 'g1-review-enrollments/v1' and policy.get('repository_id') == REPOSITORY_ID, 'enrollment policy identity')
    require(read.request('/repos/' + REPOSITORY + '/git/ref/heads/main')['object']['sha'] == trusted, 'trusted default revision moved')
    now = dt.datetime.now(dt.timezone.utc)
    if args.qualify_app:
        require(os.environ.get('REVIEWER_APP_QUALIFY') == 'true', 'App qualification flag disabled')
        require(os.environ.get('REVIEWER_APP_ENABLED') != 'true', 'qualification requires writer flag OFF')
        result = qualify_app(read, API(os.environ.get('APP_TOKEN')), trusted, os.environ.get('APP_SLUG'),
                             os.environ.get('APP_INSTALLATION_ID'), stage=args.qualification_stage or 'current')
    elif args.write:
        require(os.environ.get('REVIEWER_APP_ENABLED') == 'true', 'App write flag disabled')
        result = deliver(read, API(os.environ.get('APP_TOKEN'), writable=True), args.pr, policy, digest(policy_bytes), now, os.environ.get('APP_SLUG'), os.environ.get('APP_INSTALLATION_ID'))
    else:
        proof = snapshot(read, args.pr, policy, digest(policy_bytes), now)
        result = {'status': 'qualified-read-only', 'tuple': proof['tuple'], 'ci': proof['ci'], 'bypass_visibility': proof['bypass_visibility'], 'mutated': False}
        if policy.get('portable_review') == 'v2':
            result['review_sha256'] = contract.digest(contract.canonical(proof['receipt']))
    print(json.dumps(result, sort_keys=True))

def app_non_bypass(rules, rulesets):
    """Caller-specific evidence; the caller must be the validated App token."""
    require(isinstance(rules, list) and rules and all(isinstance(r, dict) for r in rules),
            'App effective rules are missing or malformed')
    ids = [r.get('ruleset_id') for r in rules]
    require(all(type(value) is int and value > 0 for value in ids),
            'App contributing ruleset identity is invalid')
    contributors = set(ids)
    require(isinstance(rulesets, list) and all(isinstance(r, dict) for r in rulesets),
            'App ruleset coverage is malformed')
    require(all(type(r.get('id')) is int and r['id'] > 0 for r in rulesets),
            'App ruleset detail identity is invalid')
    selected = [r for r in rulesets if r['id'] in contributors]
    require(len(selected) == len(contributors)
            and {r.get('id') for r in selected} == contributors,
            'App contributing ruleset coverage is incomplete or duplicated')
    for rule in selected:
        require(rule.get('enforcement') == 'active', 'App contributing ruleset is not active')
        require(rule.get('current_user_can_bypass') == 'never',
                'App bypass status is unknown or permits bypass')
    return {str(value): 'never' for value in sorted(contributors)}


if __name__ == '__main__':
    try:
        main()
    except (Rejected, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        # Errors contain control reasons, never HTTP payloads/headers or tokens.
        print(json.dumps({'status': 'rejected', 'reason': str(error)[:300]}))
        raise SystemExit(1)
