# Review gate

`review-gate` implements Contributions item 2 in `CONTRIBUTING.md`. It publishes
a **commit status**, with `success` under a qualifying policy path and `pending`
otherwise. The workflow job is named `evaluate`; do not require that job instead.
The status links to the evaluation log, including the reason for each PR.

## Enable enforcement

1. Merge the workflows, script, and tests into `RopeWiki/app`'s `master` branch.
   The event listener and schedule must be on the default branch (`master`).
2. Run **Review Gate** manually from Actions to initialize existing open PRs.
3. In the `master` branch protection/ruleset, require a pull request and the
   `review-gate` status, selecting GitHub Actions as its expected source when
   offered. Keep the existing required CI checks.
4. Remove native required-approval rules.

The workflow files do not modify repository protection settings. No personal
access token, repository secret, or external scheduler is needed.

## Policy interpretation

- Write access is checked using current effective repository permissions,
  including write, maintain, and admin access, rather than author associations.
- Each writer's most recent submitted review determines their position.
  `COMMENTED` and `DISMISSED` replace earlier approval/change requests;
  unsubmitted draft reviews do not. The author's own reviews cannot approve
  their PR. An approval is not automatically discarded after a new push. A
  dismissed approval stops counting.
- For the seven-day alternative, a later nonempty author comment on the PR
  answers earlier general comments and review summaries. Inline comments require
  a later nonempty author reply in the same thread, including subsequent reviewer
  followups. A general reply cannot answer inline comments. Resolving a thread
  alone does not count as a reply. The Action checks that a response exists;
  reviewers and authors still judge its substance.
- The latest activity includes PR creation, comments, submitted reviews, edits,
  pushes, and timeline metadata events such as labels and review requests.
  Verified master synchronization merges are the exception described below.
  Activity from bots counts too. CI/check/status updates do not count.
  Seven days means 168 elapsed hours, including across daylight saving changes.
- A neutral **Review gate activity #N** check records authenticated event actors
  and update timestamps for pushes/metadata changes. Commit timestamps cannot
  establish push time. If GitHub cannot establish the latest actor (for example,
  a historical push from before installation, a missing event, or deleted retained
  check data), the gate stays pending. An author comment makes the latest actor
  explicit and starts a new seven-day wait. Ties involving another actor within
  GitHub's one-second timestamp precision are treated conservatively.
- Commit statuses are shared by all PRs with the same head SHA. If several open
  PRs to `master` share a head, all must qualify before that SHA passes.

## Master synchronization exception

A merge that only brings trusted master changes into the PR branch can preserve
the existing seven-day clock and most recent meaningful participant. The
evaluator requires a saved, unambiguous activity observation on the previous
head; it never derives the clock or pusher identity from commit metadata.

For a current authenticated `pull_request_target: synchronize` event:

1. The event's previous head must be the new merge's first parent. Additional
   commits in the same push, rebases, rewritten history, and octopus merges
   conservatively restart the wait.
2. The second parent must be an ancestor of the trusted master snapshot.
3. A clean merge must have exactly the tree Git computes for those parents.
4. For conflicted merges, every conflict must be insertion-only relative to the
   common ancestor. Both sides' complete added blocks must be retained, in either
   order at each insertion point, preserving shared ancestor text and common
   added prefixes/suffixes once. Whitespace and line endings are compared exactly.
   Every byte outside the conflicts, every other file, and all file modes must
   match the automatic merge result. Deletions, replacements, renaming conflicts,
   symlink conflicts, binary conflicts, literal conflict markers, oversized
   conflict files (over 1 MiB), and ambiguous cases restart the wait.

For example, concurrent insertions producing `A+B` and `A+C` may resolve to
`A+B+C` or `A+C+B`. Keeping only one addition, editing either addition, or
adding other content restarts the wait. Nonconflicting changes elsewhere in the
same file can still be merged automatically.

The neutral activity check on the new head carries forward the prior activity
timestamp and actor. Consecutive observed synchronization merges can carry the
same clock forward. They neither answer reviewer comments nor make the PR author
the last meaningful participant. An already passing gate can remain passing;
an elapsed but still pending gate is promoted only by the daily/manual evaluation.
Later comments, reviews, metadata edits, or substantive pushes follow the normal
activity rules.

Git inspection uses an isolated bare repository with a fixed public RopeWiki/app
origin, no credentials, no inherited Git configuration, and disabled hooks.
PR Git objects are fetched for inspection but never checked out or executed;
no PR dependencies, filters, custom merge drivers, or artifacts are run.
Unavailable Git data or a failed merge inspection makes the push an ordinary
resetting event. Missing historical event attribution remains pending until a
new attributable event, such as an author comment. Exemptions cannot be
reconstructed retroactively from commit dates.

This verifies the mechanical combination of existing changes. Required CI
must still pass on the resulting head.

## Triggers and operation

PR and comment events reevaluate the policy, approve eligible reviewed PRs, and
revoke passes when the conditions stop holding. Review events first run a minimal
read-only **Review Gate Events** workflow; its completion wakes the trusted
evaluator. This handles fork PRs without giving their code a write token. The
evaluator checks out `master` explicitly and never uses event-workflow artifacts.

Pending seven-day gates are promoted once daily at **4:00 a.m.
America/Los_Angeles**, with daylight saving time handled by GitHub's timezone
schedule. Event runs preserve a still-valid seven-day pass. A manual run also
checks elapsed time and can be used after changing repository permissions.

All runs scan current open PRs to `master`, so queued event runs can coalesce
without losing a needed reevaluation. Missing activity attribution remains
pending. Metadata/API errors keep the status pending and fail the workflow for
diagnosis. Changes while evaluating are detected before posting a pass.

GitHub schedules are best effort: execution can be delayed or dropped under
load, and public-repository schedules can be disabled after 60 days without
repository activity. Event delivery and workflow startup are also asynchronous,
so a previously passing status can briefly remain visible after new activity.
An Action is not an atomic merge-time policy engine. A GitHub App with webhooks
and an external scheduler is the alternative if stronger operational guarantees
are needed.

See GitHub's [schedule documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
and [required status checks documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches#require-status-checks-before-merging).

Run the policy tests with:

```sh
python3 -m unittest discover -s .github/tests -p 'test_*.py'
```
