# Native review package v1

Use the protected repo-platform `COMMIT:MANIFEST_SHA256` to identify the
release. Obtain that exact commit from `KleinPerkins/repo-platform` (ID
`1472074383`), and its pinned Dev commit from `KleinPerkins/dev` (ID
`1459458379`), independently of the candidate PR. Check that the GitHub
repositories have those IDs and the exact commits were delivered through
protected main. The tooling does not fetch, authenticate accounts, select a
release by name or use a tag or branch as a pin.

`review-packages/native-v1/manifest.json` binds the exact inactive Dev package,
the Dev signed-admission/CI source used for integration, and this distribution's
templates and inert upstream audit copy. Dev owns the review instructions,
normalized evidence, validation, Factory adapter, and common signed-admission
code. The distribution is inert:
its assets are not installed as Actions workflows, repository policy or
selections, and it ships no signer, token, review writer or merge authority.

## Verify the upstream audit copy

For this release, check [Dev #89](https://github.com/KleinPerkins/dev/pull/89),
its [complete NR-019 witness](https://github.com/KleinPerkins/dev/pull/89#issuecomment-8243416282),
the [App approval](https://github.com/KleinPerkins/dev/pull/89#pullrequestreview-6570012068),
the [verified signed squash](https://github.com/KleinPerkins/dev/commit/11b0b664092e84f7e27b6925649b8a8cb6a21ecc)
and [original main CI](https://github.com/KleinPerkins/dev/actions/runs/52898338314/attempts/1).
The reviewed integration and protected squash must have the same exact tree,
and the original successful main run must name that squash. Check these
independently of the distribution using authenticated GitHub reads; a digest
in this release does not attest to signer identity, protected-main delivery,
or CI. For the prior Dev #87 release, use the
[runbook at the prior distribution commit](https://github.com/KleinPerkins/repo-platform/blob/51e672adc856089a4ab991820d426365542ba11b/docs/runbooks/native-review-package.md).

With both independently obtained Git sources and the approved distribution
pin, run:

```sh
python3 -I -B scripts/verify-native-review-audit.py \
  --distribution-source "$PLATFORM_GIT" --dev-source "$DEV_GIT" \
  --release "$PLATFORM_RELEASE_PIN"
```

The offline check reproduces `review-packages/native-v1/upstream-provenance.md`
from the exact Dev commit, its relevant trees, manifest, seven managed files
and three companions. It checks Git object IDs, path membership, modes, sizes
and manifest hashes, and compares the resulting audit file byte for byte.
The audit copy is never executed or installed and cannot supply source in
place of `--dev-source`.

## Prepare, verify and reverse

Use the preparer from independently verified repo-platform source, with local
Git objects for both repositories. From a new repository's committed baseline
or the existing repository's exact selected base, use:

```sh
python3 -I -B scripts/prepare-native-review-source.py \
  --distribution-source "$PLATFORM_GIT" --dev-source "$DEV_GIT" \
  --destination "$DESTINATION" --base "$DESTINATION_COMMIT" \
  --before absent --after "$PLATFORM_RELEASE_PIN"
```

The selected distribution determines the Dev pin. The preparer verifies the
distribution manifest, templates, runbook, audit file's pinned bytes, Dev
companions and the entire inactive Dev package before it prepares a Git tree.
It installs only the seven
Dev source files, never the companion App code or templates. Compare the
returned tree to the destination commit and deliver approved changes through
the repository's existing protected review and CI. No working tree, index,
ref, `.factory/review.yaml`, `review-enrollments.json`, CI, App or protection
settings are edited by the preparer. Repository-owned guidance occupying
`.github/native-review.md` or any changed managed preimage is a refusal, not a
request to take ownership. Reconcile that separately before proceeding.

For repeat verification, pass the installed release as both pins and require
the exact installed tree. For upgrade, pass the exact installed release as
`--before` and the approved next release as `--after`. Reverse by swapping the
pins, or use `--after absent` if there was no managed source before. Verify all
non-managed files and the repository's selected reviewer and settings are
unchanged. These steps only prepare trees; they do not operate the normal
new-repository command or establish that it already inherits this release.

## Qualify before any activation

This distribution has no default provider or fallback. A protected consumer
must explicitly select one qualified provider before dispatch (initially
Factory); a failure, ambiguity or missing input holds automated approval. It
must not try the broker, a second native reviewer or a manual exception to
obtain a pass. Transition to another explicitly selected producer retains
the same signed prefix and unresolved findings.

`workflow.json` is a template, not a workflow to copy and enable unchanged.
The preflight is disabled even if copied. `enrollment.json` describes an
additive selection, not a replacement enrollment. Keep the current signer,
restricted tag writer, App, CI, reviewer choice and protected settings;
confirm their identity from exact protected source. Bind the exact protected
evidence `policy` and its canonical `policy_sha256` in the selection. The
signer and App enforce the same `max_age_seconds` from the review start; a
current rubric change does not rewrite historical signed records. Apply the
Dev bridge to the existing signer and signed App admission as a protected integration, not
a second reviewer, writer or merge path. The signer must have the exact
byte-pinned local Dev normalizer. For the App, verify the existing pre-mint
reader can retrieve the same pinned file from the exact protected base in a
sparse checkout with no local normalizer. The consumer must prove each missing
contract below before replacing the literal false preflight:

1. Implement the template's protected `native-review-intake` action. It takes
   the authenticated event and current GitHub state, not PR text. Allow only
   the assigned trusted author/actor, exact repository ID, same-repository
   open PR, its intended draft or new-head scope, `opened` or `synchronize`,
   protected base and trusted workflow SHA, first attempt and selected route.
   Refuse forks, stale heads/base, unauthorized senders, ready/reopen events
   and manual commands. Jobs check out only protected base before loading
   executable actions. Candidate Git objects are review data; do not execute
   candidate code or source candidate settings with write credentials.
2. Before giving stock its existing publishing credentials, use protected
   evidence to identify the one original eligible attempt for the exact PR,
   head, base and policy, including earlier and competing attempts. A
   non-cancelling per-PR concurrency group serializes work but does not prove
   uniqueness. Check prior qualifying runs, in-flight or lost observations,
   and the signed prefix. Use Dev's `check_normalized_intake` before switching
   a PR with signed history; its legacy blockers must be resolved under the
   existing selection before transition. Hold if the earliest attempt cannot be bound; do
   not dispatch again to see what happens. The protected `recheck` mode
   validates the same claim and live revision immediately before stock,
   without reserving a second attempt. The actions return only `eligible`,
   `head` and `base`; skipped or missing outputs never start stock.
3. Qualify the pinned stock action's actual draft/new-head execution from the
   protected workflow. Match its effective protected `.factory/review.yaml`
   and review guidelines consumption to the assigned Dev instructions
   and policy. Verify exact model and effort and an included Factory Pro
   account without Extra Usage or paid fallback; do not guess or switch.
   Confirm independent security review, suggestions, steward, auto-fix and
   fix mode stay off. The stock publisher is not a signer.
4. Implement the same-job protected `native-review-observe` action. Capture
   bounded evidence of both real original stock result files, their exact
   job/run/attempt and matching counts, including unskipped validator; never
   dump prompts, credentials or arbitrary developer logs. The existing
   protected signer independently rereads the exact current revision,
   terminal attempt, settled GitHub publication, assignment, protected
   policy, citations, and any claimed resolutions. The observer names the
   `dev-normalized-publication/v1` handoff, not a deadline. The pinned Dev
   adapter and `publish_normalized_review` derive the deadline from the
   authenticated review start and selected policy, recheck the live tuple,
   enrollment, signed prefix and sequence, and use the incumbent key.
   The helper passes that same absolute UTC deadline to the existing writer
   for both `/git/tags` and `/git/refs`. The writer completes token refresh
   and request preparation before each synchronous send; verify the deadline
   after those steps and immediately before the actual POST. If time expires
   after the annotation, do not send the ref POST. Before preparing the ref,
   check that the returned annotation preserves the signed envelope and
   commit and that its server timestamp satisfies the selected deadline and
   historical admission checks. If a write is unconfirmed,
   reconcile the exact outcome without replay, including across restarts.
   Identical evidence issues no new record, changed evidence conflicts, and
   stale or ambiguous observations cannot clear anything. This template does
   not provide the existing signer with a new transport or credentials.
5. Use the same App admission and required CI on the same revision after
   readiness; App-only squash. Read back the signed result, exact original
   run, checked and merged trees, App approval and green protected main.
   An inert alternate-producer fixture does not authorize a second real
   integration or demonstrate live eligibility.

## Activation rollback and operator exception

Record exact controlled-file preimages, repository ID, gate state, selected
route, active runs and signed prefix before a scoped activation. Disable its
intake first and confirm zero new dispatches; independently reconcile admitted
or in-flight work before switching the consumer back through protected
delivery. Preserve tags, findings, threads, approvals, and unrelated
automation. Verify the intended previous selection and CI/App gate and compare
the exact managed paths to the preimages. Restore only the authorized intended
state with an eligible new event; never replay a spent event.

The operator exception is not a passing review. It is unavailable without
an independently enforced no-bypass layer for the same strict Actions
`ci-required` check and the current exact revision passing CI and all other
applicable gates. The common rule combining PR approval and CI under the same
operator bypass does not qualify. Verify effective rules, including visible
bypass lists, and candidate behavior with fixtures only before proposing an
additive CI-only layer. Preserve the original PR-only and direct-push
protections. Only the operator can choose a bound exception and record actor,
revision, time, CI and reason in a separate record. Agents never invoke one.
