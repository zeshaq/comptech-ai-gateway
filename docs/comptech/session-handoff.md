# Gateway session handoff

## Resume here on 18 December 2026

Use `codex/session-practices` for this checkpoint. It adds project settings
and documentation to `codex/reader-gateway` at `a1d594391c`. Read the
[owner rules](../../CLAUDE.md), [working agreement](../../AGENTS.md)
and [roadmap](roadmap.md). Check the branch and local edits before
choosing one outcome

Fetch the latest refs first. The six foundation steps and signed Reader
trial are already on `main` at `07886659c9`. That squash commit has the
same tree as `fd8ddc6abb` on `codex/reader-gateway`

[PR #5](https://github.com/zeshaq/comptech-ai-gateway/pull/5) was open at
`a1d594391c`. Only the isolated workflow and its guide differed from
`main`. Compare the two tips before merging to avoid applying the
Reader changes a second time

```sh
git fetch origin
git diff --stat origin/main origin/codex/reader-gateway
```

No Gateway or dashboard was listening locally on ports 4000 or 3000 at
closeout. The [restricted image](../../gateway/comptech/README.md) serves
the API only. The live deployment is separate. This session left it
unchanged and holds no GPU reservation

## Verified results

The [signed trial](plan-document-reader.md#signed-network-results) passed
with Gateway `fd8ddc6abb` and Reader `a600ef3`. Each caller completed six
invented pages in 28 crop calls. Including interruptions and retries,
78 dispatches matched 156 records. A rate limit stopped the page without
returning partial text. Both grants stayed revoked after a clean restart.
The [repeat instructions](../../gateway/comptech/README.md#optional-synthetic-reader-test)
use scripted answers and require no GPU

In the separate [offline replay](https://github.com/zeshaq/comptech-bengali-ai/blob/main/results/READER-BUDGET103.md),
Reader `704f612` needed eight calls per page. All 96 pages fit an empty
ten-call window individually. None fit the three-call example. Only 58
transcriptions were entirely correct. Budget every crop before sending
the first request. Usage was simulated and live limits stayed unchanged.
See the [Reader handoff](https://github.com/zeshaq/comptech-document-reader/blob/main/docs/handoff.md)
and [Bengali AI handoff](https://github.com/zeshaq/comptech-bengali-ai/blob/main/docs/SESSION-HANDOFF.md)

The [focused workflow](https://github.com/zeshaq/comptech-ai-gateway/actions/runs/50236513983)
passed 1,412 tests and skipped 157 at `a1d594391c`. Other checks were
[blocked or pending](self-hosted-ci.md). At `0ada4f62a4`, 286 focused tests
passed locally with cached Python dependencies, including 110 parser tests.
A fresh nonce passed when both copies agreed. A mismatch failed. Repeat
from the repository root in the test environment

```sh
env -u COMPTECH_GW_IMAGE python -B -m pytest -q --confcutdir=tests/comptech \
  tests/comptech/test_reader_body.py tests/comptech/test_reader_route.py \
  tests/comptech/test_limits.py tests/comptech/test_records.py
```

## Next Gateway milestone

Recover each application's quota after restart. File records survived a
clean restart, but the counters reset. A hard stop can lose queued final
records. First reproduce the reset with two callers and one interrupted
crop. Agree with application owners how to reconcile missing usage. Verify
that replaying recovery twice charges each attempt once, keeps unresolved
reservations and preserves both the rolling minute and UTC day limits.
Changes to limits and records require Fable review at `xhigh`

Keep grants closed while reconciling calls. Restore balances or wait for
both the rolling minute and UTC day to expire before considering reopening.
Follow the [rollback procedure](plan-document-reader.md#commission-one-private-trial)

## Before a vision trial

The owner and Bengali AI still need to approve an eligible vision release.
Compare its model list, chat replies and usage fields with the
[server contract](plan-document-reader.md#resolve-the-model-server-protocol-before-using-a-gpu).
Require native word positions, scores, matching copy versions and measured
usage. Stop at a compatibility report if the package or evidence is
missing. Do not relax the parser to accommodate a candidate

Keep the text service separate and hosted fallback off. Coordinate one
released L40S with Bengali AI only after approval. See the
[release checks](plan-document-reader.md#done-when) and [decisions](decisions.md)

## Continuing a change

For a request parser change, start with the focused
[acceptance cases](acceptance.md). Reuse the previous test report
when answering a status question. For each handoff record the tested
revision, commands, outcome, unresolved risks, rollback and next owner.
Keep credentials, raw requests and private network details out of Git

To undo a local milestone, review the patch, run `git revert <commit>`
on the feature branch and repeat the affected checks. Reverting code
does not change a deployed service
