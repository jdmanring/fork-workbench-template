# Security

## Report a fault in private

[Open a private report](https://github.com/jdmanring/fork-workbench/security/advisories/new) on GitHub. Only the maintainer can read it. Do not open an issue for a security fault, as everybody can read that.

Say which version you use (`python3 tooling/workbench.py --version`), what an attacker has to control, and what happens then.

Only the newest version is repaired. There is no promised time for an answer.

## What counts

Fork Workbench runs code of a project that its user does not control, so these are security faults:

- Code of upstream runs outside a gate: through a file name, a branch name, a setting, a Git hook or a merge.
- In the scheduled workflow, the job that runs code of upstream can get at a token that can write.
- A branch moves to a commit that the gates did not check.

These are not:

- A gate runs the tests of upstream with the permissions of the user. That is its purpose. To limit it, run it in a container or a virtual machine.
- A command in `workbench.toml` does harm. Whoever can change this file can run commands.

## Known faults

None that is serious and open.
