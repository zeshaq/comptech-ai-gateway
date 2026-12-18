# Gateway acceptance cases

Write a short plan before changing behavior. Pair every numbered task
with a condition that can fail. The following example covers a Reader
request change

| Task | Done when | Check |
| --- | --- | --- |
| 1. Bind the crop | Only the approved image and line index pass | Try the matching request, a different index, a nonce mismatch between metadata and instruction and a grant for the whole page |
| 2. Preserve the caller boundary | One caller cannot use another caller's permission or quota | Run the signed trial with both identities and the opposite caller |
| 3. Check failure accounting | Previously accepted work remains accounted for and Reader exposes no partial page | Interrupt the approved synthetic exercise after a successful crop and reconcile the receipts |

The nonce is the random part of the crop version. A fresh valid nonce
can pass when the metadata and instruction agree. Changing just one
copy must fail

For task 1 run the focused parser tests from the repository root in
the pinned test environment

```bash
env -u COMPTECH_GW_IMAGE python -B -m pytest -q tests/comptech/test_reader_body.py
```

Tasks 2 and 3 require the separate [signed test protocol](plan-document-reader.md#done-when).
Keep [required checks](self-hosted-ci.md) and the [owner review rules](../../CLAUDE.md)
in place. A passing parser test covers only the parser. Report any
unverified conditions and keep the route closed until its release
requirements and approvals are met
