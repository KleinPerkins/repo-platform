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
