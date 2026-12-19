# Isolated runner for Comptech Gateway checks

The focused [Comptech Reader workflow](../../.github/workflows/comptech-reader-ci.yml)
runs on a repository-scoped Ubuntu 24.04 self-hosted runner. Its custom
`gateway-ci` label keeps it separate from unrelated workflows. It installs
the locked proxy development dependencies and runs `tests/comptech`.

With the workflow unchanged, the runner executes pull requests only when
their branch is in this repository, and a pull request from a fork runs
on a GitHub-hosted machine instead and fails with a message, so the check
never passes without the tests. A fork can edit the workflow, so this is
not the boundary: the repository requires a maintainer to approve
workflows from every outside contributor before they run. Read a fork's
workflow changes before approving. To test a fork's change, a maintainer
pushes it to a branch here.
The job has read-only contents permission and does not consume
deployment credentials. The VM has its own Docker daemon for image tests.
Its network can reach public package and GitHub endpoints. Firewall rules
block private IPv4 and IPv6 destinations and access to services on the
virtualization host.

The workflow runs on every pull request to `main`. The tests read files
across the repository, including `deploy/`, `model-server/` and the
licence files, so a list of paths would miss some of them.

## What each job brings with it

Each job downloads uv 0.10.9 into its own temporary folder and refuses
to run if the file's SHA-256 digest differs from the published one. The
uv cache, the managed Python 3.12 and the uv settings folder also live in
that temporary folder, which the runner empties after the job. A job
therefore never uses a uv, a Python or a package cache left by an earlier
job. The locked dependencies are checked against the hashes in `uv.lock`.

## What remains trusted

The runner process and the VM persist between jobs. Code in a pull request
from this repository runs on the VM before anyone reviews it, so it could
change the runner, the system tools such as `curl` and `sha256sum`, or the
Docker daemon, and so affect later jobs. The uv digest check runs on the
same VM, so it cannot detect a compromised runner, which could report
success without running the tests. Such code could also read anything
stored on the VM. Only people with write access can
open such a pull request. Treat workflows on the custom label as trusted
repository code. Do not add production secrets, host mounts or host Docker
socket access. Keep the VM patched and rebuild it if the runner or guest
appears compromised. A runner that starts from a fresh VM for every job
would remove this risk; it needs a change on the virtualization host.

## Status of the check

No check on `main` is required: the branch has no protection rules. This
check reports on the Comptech tests only and does not replace the upstream
LiteLLM test matrix.
