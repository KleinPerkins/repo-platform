#!/usr/bin/env python3
"""File actionable P3 issues from the App-approved review of a merged PR."""
import argparse
import base64
import os
from difflib import SequenceMatcher
from urllib.parse import quote

from review_runner import load

app = load('reviewer_app')
contract = app.contract
require = contract.require


def approved_record(api, prefix, pull):
    number = pull['number']
    if pull.get('merged') is not True or pull.get('merged_by', {}).get('id') != app.BOT_ID:
        return None
    head = pull['head']['sha']
    approvals = [row for row in api.pages(prefix + f'/pulls/{number}/reviews')
                 if row.get('user', {}).get('id') == app.BOT_ID and row.get('state') == 'APPROVED'
                 and row.get('commit_id') == head and isinstance(row.get('body'), str)
                 and row['body'].startswith(contract.APPROVAL)
                 and contract.timestamp(row['submitted_at']) <= contract.timestamp(pull['merged_at'])]
    if not approvals:
        return None
    approval = max(approvals, key=lambda row: row['id'])
    merge = api.request(prefix + '/git/commits/' + pull['merge_commit_sha'])
    require(len(merge['parents']) == 1 and merge['sha'] == pull['merge_commit_sha'], 'merge identity differs')
    base = merge['parents'][0]['sha']
    comments = [c for c in api.pages(prefix + f'/issues/{number}/comments')
                if contract.timestamp(c['created_at']) <= contract.timestamp(approval['submitted_at'])]
    for comment in comments:
        body = comment.get('body') or ''
        if (not body.startswith(contract.MARKER) or comment['user']['id'] != app.OWNER_ID
                or comment['user']['type'] != 'User' or comment['created_at'] != comment['updated_at']):
            continue
        record = contract.parse(body.removeprefix(contract.MARKER))
        if approval['body'] != contract.APPROVAL + contract.digest(contract.canonical(record)):
            continue
        current = record['tuple']
        require(all(current[k] == value for k, value in {'pr': number, 'pr_node_id': pull['node_id'],
                'head_sha': head, 'base_sha': base, 'repository': app.REPOSITORY,
                'repository_id': app.REPOSITORY_ID}.items()), 'P3 review differs from merge')
        # The exact App approval digest binds the historical rubric.
        contract.validate_record(record, current, contract.timestamp(approval['submitted_at']),
                                 passing=True, historical=True)
        return record
    raise contract.Invalid('approved P3 review record is unavailable')


def permalink(api, prefix, pull, finding):
    path = quote(finding['path'], safe='/')
    head = pull['head']['sha']
    merged = pull['merge_commit_sha']
    link = f"https://github.com/{app.REPOSITORY}/blob/{merged}/{path}"
    try:
        def lines(revision):
            value = api.request(prefix + f'/contents/{path}?ref={revision}')
            require(value.get('encoding') == 'base64', 'file content unavailable')
            return base64.b64decode(value['content']).decode().splitlines()
        before, after = lines(head), lines(merged)
    except (app.Rejected, ValueError, TypeError, KeyError):
        return f"https://github.com/{app.REPOSITORY}/pull/{pull['number']}/files"
    line = finding['line'] - 1
    for source, destination, count in SequenceMatcher(None, before, after, autojunk=False).get_matching_blocks():
        if source <= line < source + count:
            return link + f'#L{destination + line - source + 1}'
    return link


def file_issues(api, number):
    prefix = '/repos/' + app.REPOSITORY
    pull = api.request(prefix + f'/pulls/{number}')
    record = approved_record(api, prefix, pull)
    if record is None:
        return 0
    findings = record['p3']
    if not findings:
        return 0
    issues = api.pages(prefix + '/issues?state=all')
    filed = 0
    for finding in findings:
        key = contract.digest(contract.canonical([app.REPOSITORY_ID, number, finding['id']]))
        marker = f'<!-- dev-review-p3:{key} -->'
        if any('pull_request' not in row and (row.get('body') or '').startswith(marker + '\n')
               for row in issues):
            continue
        parts = [marker, f"Minor follow-up from #{number}.",
                 f"[Affected code]({permalink(api, prefix, pull, finding)})"]
        for title, field in [('When it happens', 'trigger'), ('Observed behavior', 'observed'),
                             ('Expected behavior', 'expected'), ('Why it matters', 'consequence'),
                             ('Acceptance check', 'acceptance')]:
            parts.append('### ' + title + '\n\n' + '\n'.join('    ' + line for line in
                         finding[field].splitlines()))
        result = api.request(prefix + '/issues', 'POST', {
            'title': finding['title'].replace('@', '＠'), 'body': '\n\n'.join(parts)})
        require(isinstance(result, dict) and type(result.get('number')) is int,
                'P3 issue write is unconfirmed')
        filed += 1
    return filed


def pushed_merge_numbers(api, event, revision):
    before = event.get('before')
    require(event.get('ref') == 'refs/heads/main' and event.get('deleted') is False
            and contract.matching(revision, r'[0-9a-f]{40}') and event.get('after') == revision
            and contract.matching(before, r'[0-9a-f]{40}') and before != '0' * 40,
            'push does not match the checked-out main revision')
    prefix = '/repos/' + app.REPOSITORY
    comparison = api.pages(prefix + f'/compare/{before}...{revision}', key='commits')
    commits = [entry['sha'] for entry in comparison]
    require(revision in commits and all(contract.matching(commit, r'[0-9a-f]{40}') for commit in commits),
            'push comparison does not contain the main revision')
    numbers = set()
    for commit in commits:
        for row in api.pages(prefix + f'/commits/{commit}/pulls'):
            if (row.get('merged_at') and row.get('merge_commit_sha') == commit
                    and row.get('base', {}).get('ref') == 'main'):
                numbers.add(row['number'])
    return sorted(numbers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pr', type=int)
    args = parser.parse_args()
    api = app.API(os.environ.get('P3_GITHUB_TOKEN'), writable=True)
    app.bind_phase(api, os.environ.get('GITHUB_REPOSITORY'))
    event = app.verify_event_phase(os.environ, app.REPOSITORY)
    if os.environ.get('GITHUB_EVENT_NAME') == 'push':
        numbers = pushed_merge_numbers(api, event, os.environ.get('GITHUB_SHA'))
    elif args.pr:
        numbers = [args.pr]
    else:
        prefix = '/repos/' + app.REPOSITORY
        numbers = [row['number'] for row in api.pages(prefix + '/pulls?state=closed')
                   if row.get('merged_at') and row.get('base', {}).get('ref') == 'main']
    failures = 0
    for number in numbers:
        try:
            print(f'PR {number}: filed {file_issues(api, number)} follow-up issues')
        except (ValueError, OSError, KeyError, TypeError, app.Rejected):
            failures += 1
            print(f'PR {number}: follow-up reconciliation failed and can be retried')
    raise SystemExit(bool(failures))


if __name__ == '__main__':
    main()
