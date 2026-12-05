# repo-platform

Repo-platform checks whether an explicitly selected checkout can enter the Dev
development workflow. It checks the checkout and Git directories,
the immutable GitHub repository ID, the Skills discovery receipt and Dev's
current policy. Dev's Personal setup supplies the launcher and the authorized
checkout inventory. Codex project verification is available as an additional
check for callers that select a registered project.

## Preview a checkout

From Factory or Terminal, use the standalone command installed by Dev and the
absolute path already admitted by the Dev owner.

```sh
repo-platform preview "$checkout"
repo-platform adopt "$checkout"
repo-platform create sample.product --dry-run
```

The standalone command uses Dev's current physical checkout evidence. Its
result includes the checkout identity, observation time and private recovery
key. Pending retries and GitHub reset times follow that identity when switching
clients. If the only owner record predates path selection, renew it through
Dev. Creation delegates to Dev's product scaffold and defaults to private.

The existing Codex launcher also verifies the live project and retains its
native output fields.

```sh
bash ~/dev/bootstrap.sh --profile personal-codex repo-platform preview \
  "$checkout" --project-id "$project_id"
```

Use `--thread-id` to identify a linked worktree's Codex chat. If you know the
expected immutable GitHub ID, pass it with `--repository-id`. Use
`--expected-title` to include a display-title comparison.

The JSON output reports the selected checkout, local HEAD, GitHub default
branch and revision, delivery policy, and any warnings. Preview retries
temporary provider or native connection failures. It leaves the Skills snapshot
and any saved adoption and recovery records unchanged.

## Adopt a checkout

Use `adopt` with the same selection to recheck the live evidence and record a
successful adoption. If required discovery evidence is stale, the configured
Skills owner can refresh it during adoption. This applies to the selected
checkout and any admitted worktree sharing its Git directories. The result
records the observations used for those related worktrees. A failed adoption
preserves the previous accepted record. Each repository's owners govern source
changes, review, merge and release.

If GitHub throttles a public repository read and reports a reset time,
`adopt` saves that time privately. Subsequent previews and adoption attempts
for the same selection report the wait without contacting GitHub or opening
the checkout. At the reported time, run the command again to recheck the
evidence. If GitHub supplies no usable future reset, adoption records a case
for the operator to diagnose through Dev's public GitHub reader.
