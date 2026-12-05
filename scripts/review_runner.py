#!/usr/bin/env python3
"""Request a fresh review of a Dev PR from a configured reviewer."""
import argparse
import fcntl
import importlib.util
import os
import selectors
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

# Support Python isolated mode and imports from the workflow and test harness.
def load(name):
    path = Path(__file__).with_name(name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = load('review_contract')
legacy = load('local_review')
creation = load('create_review_pr')
require = contract.require
MAX_INPUT = legacy.MAX_INPUT


def status_log(root, **event):
    with (root / 'progress.jsonl').open('ab') as stream:
        stream.write(contract.canonical(dict(event, at=contract.utc())) + b'\n')
        stream.flush()
        os.fsync(stream.fileno())


def private_state(path):
    root = path.resolve()
    root.mkdir(mode=0o700, parents=False, exist_ok=True)
    require(root.is_dir() and root.stat().st_uid == os.getuid()
            and root.stat().st_mode & 0o077 == 0, 'review state must be private')
    return root


def config(path):
    require(path.is_file() and path.stat().st_uid == os.getuid()
            and path.stat().st_mode & 0o077 == 0, 'review configuration must be private')
    value = contract.parse(path.read_bytes())
    require(isinstance(value, dict) and set(value) == {'scope', 'routes'}
            and value['scope'] == 'personal' and isinstance(value['routes'], list)
            and 0 < len(value['routes']) <= 8, 'invalid Personal review configuration')
    names = set()
    for route in value['routes']:
        require(isinstance(route, dict) and contract.matching(route.get('name'), '[A-Za-z0-9_.-]{1,64}')
                and route['name'] not in names, 'invalid or repeated route')
        names.add(route['name'])
        kind = route.get('kind')
        fields = {'name', 'kind', 'repository_id', 'timeout'}
        require(type(route.get('timeout')) is int and 1 <= route['timeout'] <= 3600
                and type(route.get('repository_id')) is int and route['repository_id'] > 0,
                'invalid route scope or deadline')
        if kind == 'local':
            require(set(route) == fields | {'port', 'model'} and type(route['port']) is int
                    and 1 <= route['port'] <= 65535 and contract.bounded_text(route['model'], 200),
                    'invalid local model route')
        elif kind == 'codex':
            require(set(route) == fields | {'cli', 'profile', 'credential_store'}
                    and isinstance(route['cli'], str) and Path(route['cli']).is_absolute()
                    and isinstance(route['profile'], str) and Path(route['profile']).is_absolute()
                    and route['credential_store'] in ('keyring', 'file'), 'invalid hosted Codex route')
        else:
            require(kind == 'agent' and set(route) == fields | {'argv'}
                    and isinstance(route['argv'], list) and route['argv']
                    and all(contract.bounded_text(arg, 4096) for arg in route['argv'])
                    and Path(route['argv'][0]).is_absolute(), 'invalid trusted agent command')
    return value['routes']


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def run_child(argv, *, cwd, input_data, timeout, env, on_start, on_chunk=None):
    # Bound stdout and stderr together. Only stdout reaches the report parser.
    with tempfile.TemporaryFile() as source, selectors.DefaultSelector() as selector:
        source.write(input_data)
        source.seek(0)
        child = subprocess.Popen(argv, cwd=cwd, stdin=source, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env=env, start_new_session=True)
        try:
            on_start()
            for stream in (child.stdout, child.stderr):
                selector.register(stream, selectors.EVENT_READ)
            stdout = bytearray()
            received = 0
            deadline = time.monotonic() + timeout
            while selector.get_map():
                remaining = deadline - time.monotonic()
                require(remaining > 0, 'review process deadline')
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    received += len(chunk)
                    require(received <= legacy.MAX_OUTPUT, 'review process output limit')
                    if key.fileobj is child.stdout:
                        stdout.extend(chunk)
                        if on_chunk is not None:
                            on_chunk(chunk)
            require(child.wait(timeout=max(0.1, deadline - time.monotonic())) == 0, 'review process failed')
            return bytes(stdout)
        finally:
            try:
                legacy.stop(child)
            finally:
                child.stdout.close()
                child.stderr.close()


def invoke(route, packet, instructions, progress, *, schema=contract.REPORT_SCHEMA):
    data = contract.canonical({'instructions': instructions, 'packet': packet, 'response_schema': schema})
    require(len(data) <= MAX_INPUT, 'review packet exceeds limit')
    if route['kind'] == 'local':
        body = contract.canonical({'model': route['model'], 'stream': False,
                'response_format': {'type': 'json_schema', 'json_schema': {
                    'name': 'dev_review', 'strict': True, 'schema': schema}},
                'messages': [{'role': 'system', 'content': instructions},
                             {'role': 'user', 'content': contract.canonical(packet).decode()}]})
        request = urllib.request.Request(f"http://127.0.0.1:{route['port']}/v1/chat/completions",
                                        data=body, headers={'Content-Type': 'application/json'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        progress('local_request_started')
        with opener.open(request, timeout=route['timeout']) as response:
            progress('service_acknowledged')
            raw = response.read(legacy.MAX_OUTPUT + 1)
        require(len(raw) <= legacy.MAX_OUTPUT, 'local response exceeds limit')
        choice, = contract.parse(raw)['choices']
        require(choice.get('finish_reason') == 'stop' and not choice['message'].get('tool_calls'),
                'local model did not complete a no-tool report')
        result = contract.parse(choice['message']['content'])
    elif route['kind'] == 'codex':
        with tempfile.TemporaryDirectory(prefix='dev-hosted-review-') as scratch:
            root = Path(scratch)
            instruction_file = root / 'instructions.txt'
            instruction_file.write_text(instructions)
            final = root / 'final.json'
            output_schema = root / 'response-schema.json'
            output_schema.write_bytes(contract.canonical(schema))
            env = {key: os.environ[key] for key in ('PATH', 'HOME', 'USER', 'LANG', 'TMPDIR')
                   if key in os.environ}
            env['CODEX_HOME'] = route['profile']
            argv = [route['cli'], 'exec', '--strict-config', '--ignore-user-config', '--ignore-rules',
                    '--ephemeral', '--json', '--skip-git-repo-check', '--sandbox', 'read-only',
                    '-C', scratch, '-c', 'approval_policy="on-request"', '-c', 'project_doc_max_bytes=0',
                    '-c', 'forced_login_method="chatgpt"', '-c', 'features.shell_tool=false',
                    '-c', 'features.plugins=false', '-c', 'cli_auth_credentials_store='
                    + contract.canonical(route['credential_store']).decode(), '-c',
                    'model_instructions_file=' + contract.canonical(str(instruction_file)).decode(),
                    '--output-schema', str(output_schema), '--output-last-message', str(final), '-']
            buffer = bytearray()
            def observe(chunk):
                buffer.extend(chunk)
                while b'\n' in buffer:
                    line, _, remainder = buffer.partition(b'\n')
                    buffer[:] = remainder
                    try:
                        event = contract.parse(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get('type') == 'turn.started':
                        progress('review_turn_started')
            raw = run_child(argv, cwd=scratch, input_data=contract.canonical(packet),
                             timeout=route['timeout'], env=env, on_chunk=observe,
                             on_start=lambda: progress('process_started'))
            require(final.is_file() and final.stat().st_size <= legacy.MAX_OUTPUT,
                    'hosted review has no final report')
            _, result = legacy.captured_report(raw, final.read_text(), lambda value: value)
    else:
        # Commands are configured in a private, trusted environment file. The adapter
        # owns provider auth and must run a fresh no-tool review from the packet alone.
        with tempfile.TemporaryDirectory(prefix='dev-independent-review-') as scratch:
            env = {key: os.environ[key] for key in ('PATH', 'HOME', 'USER', 'LANG', 'TMPDIR',
                                                   'CODEX_HOME') if key in os.environ}
            for key in os.environ:
                if key.startswith('DEV_REVIEW_AUTH_'):
                    env[key] = os.environ[key]
            raw = run_child(route['argv'], cwd=scratch, input_data=data, timeout=route['timeout'],
                             env=env, on_start=lambda: progress('process_started'))
        result = contract.parse(raw)
    progress('report_returned')
    return result, raw


def target(api, name, number):
    prefix = '/repos/' + name
    repository = api.call('GET', prefix)
    require(repository.get('full_name') == name and repository.get('id') == creation.REPOSITORY_ID
            and repository.get('private') is False and repository.get('default_branch') == 'main',
            'repository identity is outside this release')
    pr = api.call('GET', prefix + f'/pulls/{number}')
    repository_id = repository['id']
    require(pr.get('state') == 'open' and pr.get('merged') is False
            and pr.get('number') == number and pr['base']['ref'] == 'main'
            and all(pr[k]['repo']['id'] == repository_id for k in ('head', 'base')),
            'PR is outside the supported review scope')
    base = api.call('GET', prefix + '/git/ref/heads/main')['object']['sha']
    require(pr['base']['sha'] == base, 'PR base changed')
    return pr, base


def page_comments(api, prefix, number):
    result = []
    for page in range(1, 101):
        rows = api.call('GET', prefix + f'/issues/{number}/comments?per_page=100&page={page}')
        require(isinstance(rows, list), 'invalid review comment response')
        result.extend(rows)
        if len(rows) < 100:
            return result
    raise contract.Invalid('review comment page limit')


def freeze(repo, name, pr, base, context):
    git = lambda *args: legacy.git(repo, *args)
    head = pr['head']['sha']
    raw_policy = git('show', base + ':.github/review-enrollments.json')
    policy = contract.parse(raw_policy)
    require(policy.get('repository_id') == creation.REPOSITORY_ID and name in policy['repository_names']
            and policy.get('portable_review') == 'v2', 'portable review policy is not active on the base')
    merge = git('merge-base', base, head).decode().strip()
    diff = git('diff', '--no-ext-diff', '--no-textconv', '--no-color', '--binary', base + '...' + head, '--')
    core = {'repository': name, 'repository_id': creation.REPOSITORY_ID, 'head_sha': head, 'base_sha': base,
            'merge_base_sha': merge, 'diff_sha256': contract.digest(diff), 'policy_sha256': contract.digest(raw_policy)}
    packet = legacy.frozen_input(repo, dict(core, origin_account='portable-review'), raw_policy)
    packet.pop('trusted_policy')
    packet['tuple'] = contract.validate_tuple(dict(core, pr=pr['number'], pr_node_id=pr['node_id']))
    packet['trusted_policy'] = git('show', base + ':AGENTS.md').decode()
    packet['context'] = {}
    for path in context:
        require(contract.matching(path, '[A-Za-z0-9_./-]+') and not path.startswith(('/', '-'))
                and all(part not in ('.', '..', '') for part in path.split('/')), 'invalid context path')
        revisions = {}
        for side, revision in [('head', head), ('base', base)]:
            entry = git('ls-tree', revision, '--', path)
            if entry:
                require(entry.startswith((b'100644 blob ', b'100755 blob ')), 'context must be a regular file')
                revisions[side] = git('show', revision + ':' + path).decode()
        require(bool(revisions), 'context file is absent from both revisions')
        packet['context'][path] = revisions
    return packet


def inherited(comments, current, sender_id):
    candidates = [comment for comment in comments if isinstance(comment.get('body'), str)
                  and comment['body'].startswith(contract.MARKER)
                  and (comment.get('user') or {}).get('id') == sender_id
                  and (comment.get('user') or {}).get('type') == 'User']
    if not candidates:
        return [], []
    latest = max(candidates, key=lambda comment: comment['id'])
    anchor = contract.parse(latest['body'].removeprefix(contract.MARKER))['tuple']
    require(all(anchor[k] == current[k] for k in ('repository_id', 'pr', 'pr_node_id')), 'prior PR binding differs')
    prior, blockers = contract.choose_record(comments, anchor, datetime.now(timezone.utc), sender_id,
                                            passing=False, historical=True)
    return blockers, prior['p3']


def capture(api, root, repo, name, number, routes, context):
    status_log(root, stage='preflight_started')
    check = 'verify GitHub access and the PR'
    try:
        creation.owner(api.call('GET', '/user'))
        pr, base = target(api, name, number)
        creation.owner(pr['user'])
        check = 'prepare the exact change and requested context'
        packet = freeze(repo, name, pr, base, context)
        current = packet['tuple']
        check = 'load prior review records'
        prefix = '/repos/' + name
        comments = page_comments(api, prefix, number)
        packet['prior_blockers'], packet['prior_p3'] = inherited(comments, current, creation.OWNER_ID)
        check = 'verify that the configured routes are allowed for this repository'
        for route in routes:
            require(route['repository_id'] == current['repository_id'], 'route not authorized for this repository')
    except (ValueError, TypeError, KeyError, OSError, legacy.CaptureError, subprocess.SubprocessError):
        status_log(root, stage='preflight_rejected', reason=f'Dev could not {check}. No reviewer was started.')
        raise
    for route in routes:
        attempt = uuid.uuid4().hex
        progress = lambda stage: status_log(root, attempt=attempt, route=route['name'], stage=stage)
        started = contract.utc()
        progress('dispatch')
        try:
            report, raw = invoke(route, packet, contract.RUBRIC, progress)
            contract.validate_report(report)
            require({row['id'] for row in report['resolutions']}
                    <= {row['id'] for row in packet['prior_blockers'] + packet['prior_p3']}, 'unknown resolution')
        except (ValueError, OSError, KeyError, TypeError, legacy.CaptureError, subprocess.SubprocessError):
            progress('failed_to_return_a_usable_report')
            if route is not routes[-1]:
                progress('trying_fallback')
            continue
        progress('validated')
        record = {'schema': contract.SCHEMA, 'id': attempt, 'tuple': current, 'route': route['name'],
                  'started_at': started, 'completed_at': contract.utc(), 'report': report,
                  'p3': contract.pending_p3(packet['prior_p3'], report),
                  'rubric_sha256': contract.digest(contract.RUBRIC.encode()), 'capture_sha256': contract.digest(raw)}
        body = contract.MARKER + contract.canonical(record).decode()
        require(len(body.encode()) <= contract.MAX_RECORD, 'review record exceeds publication limit')
        # Recheck both frozen bytes and remote identity before publishing any review.
        fresh, fresh_base = target(api, name, number)
        require(freeze(repo, name, fresh, fresh_base, context) == {k: v for k, v in packet.items()
                if k not in ('prior_blockers', 'prior_p3')} and page_comments(api, prefix, number) == comments,
                'PR, context, or prior findings changed during review')
        posted = api.call('POST', prefix + f'/issues/{number}/comments', {'body': body})
        require(posted.get('body') == body and posted['user']['id'] == creation.OWNER_ID,
                'review publication is unconfirmed')
        progress('published')
        remaining = {row['id'] for row in packet['prior_blockers']}
        if report['coverage'] == 'complete':
            remaining.difference_update(row['id'] for row in report['resolutions']
                                        if any(prior['id'] == row['id'] and prior['reviewed_head'] != current['head_sha']
                                               for prior in packet['prior_blockers']))
        return 'fail' if remaining else contract.verdict(report)
    status_log(root, stage='all_review_routes_unavailable')
    return 'unavailable'


def ready(api, repo, name, number):
    creation.owner(api.call('GET', '/user'))
    pr, base = target(api, name, number)
    creation.owner(pr['user'])
    require(pr['draft'] is True, 'PR is already ready')
    current = freeze(repo, name, pr, base, [])['tuple']
    prefix = '/repos/' + name
    contract.choose_record(page_comments(api, prefix, number), current,
                           datetime.now(timezone.utc), creation.OWNER_ID)
    latest, live_base = target(api, name, number)
    require(latest['head']['sha'] == current['head_sha'] and live_base == base
            and latest['node_id'] == current['pr_node_id'] and latest['draft'] is True,
            'PR changed before requesting readiness')
    response = api.call('POST', '/graphql', {
        'query': 'mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})'
                 '{pullRequest{id isDraft headRefOid baseRefOid}}}',
        'variables': {'id': current['pr_node_id']}})
    value = response['data']['markPullRequestReadyForReview']['pullRequest']
    require(value == {'id': current['pr_node_id'], 'isDraft': False, 'headRefOid': current['head_sha'],
                     'baseRefOid': base}, 'readiness changed concurrently or is unconfirmed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('request', 'status', 'ready'))
    parser.add_argument('--state', type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--repo', type=Path, default=Path.cwd())
    parser.add_argument('--repository', choices=creation.NAME_PHASES, default=creation.REPOSITORY)
    parser.add_argument('--pr', type=int)
    parser.add_argument('--context', action='append', default=[])
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == 'ready':
            require(args.pr and args.pr > 0, 'ready requires a PR number')
            ready(creation.Github(), args.repo, args.repository, args.pr)
            print('PR marked ready for review.')
            return 0
        require(args.state is not None, 'request and status require a private state directory')
        root = private_state(args.state)
        if args.action == 'status':
            path = root / 'progress.jsonl'
            print(path.read_text() if path.exists() else 'No review attempt recorded.')
            return 0
        require(args.config and args.pr and args.pr > 0, 'request requires review configuration and PR number')
        with (root / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = capture(creation.Github(), root, args.repo, args.repository, args.pr,
                             config(args.config), args.context)
        print(result)
        return 0 if result == 'pass' else 1
    except (ValueError, TypeError, KeyError, OSError, legacy.CaptureError, subprocess.SubprocessError):
        print('Review stopped. Check the private progress record and verify the PR, route configuration, and access.',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
