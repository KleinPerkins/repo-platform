# Protected PR delivery

The policy on protected `main` selects the review procedure for
`KleinPerkins/repo-platform` (repository ID `1472074383`). The cutover PR uses
the existing enrolled review and required CI on its protected base. The new
mode takes effect when the App merges the cutover into `main`. Both modes
require the authorized GitHub PR creator. Reviews for historical merges are
read under the policy that governed those merges. Follow
[Dev's cutover procedure](https://github.com/KleinPerkins/dev/blob/main/docs/github-delivery.md#portable-review-cutover).

With v2 active, Factory uses the authorized Personal GitHub identity to push a
branch and open a draft. The authoring agent calls the protected review runner
with a fresh independent local or hosted reviewer. The private route inventory
binds every reviewer to this repository ID. See
[Dev's runner configuration](https://github.com/KleinPerkins/dev/blob/main/docs/local-review.md#portable-review).

Use a clean candidate checkout and the runner from the protected base or a
verified release of those same bytes. Run `request` for the draft, address any
blocking findings, then run `ready` after a complete passing review for the
exact head, base and policy. Refresh the review if any of these inputs change.
If the runner rejects a PR or its review inputs before dispatch, check the
private progress record for the step that stopped it.

GitHub Actions runs the existing adoption and recovery shards and the
`ci-required` aggregate. The Reviewer App validates the independent review and
required CI, approves the exact head, and owns the squash. After merge, the
follow-up workflow files any surviving P3 from that approved review. The
workflow supports replay for an individual merged PR.

The adoption is proven when a real Factory-authored draft reaches an App-owned
squash through this path with the Codex client unavailable. Capture the PR,
the independent review receipt, the matching CI result and the App merge
evidence.

## Prepare inert review source

For versioned repo-platform releases, follow the
[native review package runbook](native-review-package.md). The Dev-only command
below remains available for explicitly preparing or recovering bare Dev source.

From trusted repo-platform source, run
`python3 -I -B scripts/prepare-native-review-source.py --help`. It prepares a
Git tree for the repository owner to review through normal protected delivery.
It does not change the checkout, its index or refs, or install another runtime.
The Dev profile remains the owner of launcher releases.

1. Supply local `--dev-source` Git objects independently obtained from
   `KleinPerkins/dev` (repository ID `1459458379`). The command does not fetch
   objects or establish their hosted release status. Obtain `COMMIT:MANIFEST_SHA256`
   pins from approved protected delivery evidence. Dev v1 requires a SHA-1
   source repository and the full 40-character commit ID, not a ref or an
   abbreviation. The command authenticates the inactive Dev v1 manifest and
   every member's mode, length and digest.
   Trusted repo-platform code owns the exact destination inventory; neither a
   manifest nor a command-line argument can add or remap a path.
2. To prepare first installation or inheritance into a new repository,
   supply `--destination`, its full `--base` commit ID (40 hex characters for
   SHA-1 or 64 for SHA-256), `--before absent`, and
   the approved `--after` pin. A new repository does not pick a pin by default.
   An existing file on a managed path, including repository-written
   `.github/native-review.md`, is a conflict rather than an invitation to take
   ownership.
3. To update, supply the installed release pin as `--before` and the approved
   compatible release pin as `--after`. To verify an unchanged installation,
   supply the same pin for both. A changed preimage stops either operation.
4. To recover, explicitly select the current release pin as `--before` and the
   previously approved compatible release pin as `--after`. Use `--after absent`
   when the prior approved state had no managed source. On a conflict,
   preserve the repository's current source and reconcile it before trying
   again. The operation does not choose a downgrade or rewrite history.

Inspect the returned tree against the destination commit before proposing it
through ordinary source review. No release is selected here. Preparing a
tree writes Git objects using an isolated scratch index and configuration.
It does not change enrollment, workflow routing, preferences or hosted
activation, and is not evidence that a release is eligible for any of them.
