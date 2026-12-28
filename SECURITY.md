# Security

## Report a vulnerability in private

[Open a private report](https://github.com/jdmanring/fork-workbench/security/advisories/new) on GitHub. Only the maintainer can read it. Do not open an issue for it: everybody can read those.

Say which version you use (`python3 tooling/workbench.py --version`), what an attacker has to control, and what happens then.

Only the newest version gets fixes. No response time is promised.

## What counts

Fork Workbench runs code from a project that its user does not control, so these are vulnerabilities:

- Upstream's code runs outside a gate: through a file name, a branch name, a setting, a Git hook or a merge.
- In the scheduled workflow, the job that runs upstream's code can reach a token with write access.
- A branch moves to a commit that the gates did not check.

These are not:

- A gate runs upstream's tests with the permissions of the user. That is its purpose. To limit it, run it in a container or a virtual machine.
- A command in `workbench.toml` does harm. Whoever can change this file can run commands.

## Known vulnerabilities

None known.
