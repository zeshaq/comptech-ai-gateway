# Isolated runner for Comptech Gateway checks

The focused [Comptech Reader workflow](../../.github/workflows/comptech-reader-ci.yml)
runs on a repository-scoped Ubuntu 24.04 self-hosted runner. Its custom
`gateway-ci` label keeps it separate from unrelated workflows. It installs
the locked proxy development dependencies and runs `tests/comptech`.

The runner executes pull requests only when their branch is in this
repository. The job has read-only contents permission and does not consume
deployment credentials. The VM has its own Docker daemon for image tests.
Its network can reach public package and GitHub endpoints. Firewall rules
block private IPv4 and IPv6 destinations and access to services on the
virtualization host.

The runner process is persistent. Treat workflows on the custom label as
trusted repository code. Do not add production secrets, host mounts or host
Docker socket access. Keep the VM patched and rebuild it if the runner or
guest appears compromised.

This focused runner does not replace the upstream LiteLLM test matrix.
On 18 December 2026 the [Reader job](https://github.com/zeshaq/comptech-ai-gateway/actions/runs/50236513983)
at `a1d594391c` passed 1,412 tests and skipped 157. GitHub reported a
billing block on other checks, including
[Semgrep](https://github.com/zeshaq/comptech-ai-gateway/actions/runs/50236514160/job/154938701623).
Check billing and rerun blocked jobs before relying on the full suite
