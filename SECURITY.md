# Security

rerunnable runs code you did not write: the install scripts, tests and documented commands of the project it audits. This page says how that code is contained and where the containment ends.

## Reporting a problem

Please report security problems privately through GitHub's "Report a vulnerability" button on the repository's Security tab, not in a public issue. Include the version (`rerunnable --version`), the command you ran, and a project or fixture that shows the problem if you have one. You should get a reply within a week.

Security fixes go into the latest release only.

## What the sandbox does

Every command from the audited project runs in a Docker container that:

- runs as an unprivileged user (uid 10001), with all Linux capabilities dropped and `no-new-privileges` set;
- has memory (swap off), CPU, process count and time limits;
- sees the repo through a read-only mount and works on a copy of it;
- has no network at all, except during the install step;
- during install, reaches the network only through a proxy that allows HTTPS to the package index and any hosts the project's manifests name. The proxy runs in its own read-only container, refuses everything else, and logs every request to `net/requests.jsonl`.

The model, when configured, is called from the host, not from a container. The API key is never passed into a container, logged, cached or written to a report. Text from the audited repo reaches the model wrapped and marked as data. Commands the model asks to run go through a policy check (no inline shell scripts, container tools, privilege tools, network tools or system package managers) and then run in the same sandbox as everything else. Patches the model writes can only touch files inside a throwaway copy of the repo.

## What it does not protect against

- Docker is not a virtual machine. Containers share the host's kernel. A kernel or Docker escape would reach the host. Audit untrusted projects on a machine or VM you can afford to lose, not on one that holds secrets.
- Access to Docker is root access. rerunnable needs to talk to the Docker daemon, and anything that can do that can control the host. Run it as a user you would trust with that.
- Install scripts can send data to the package index and to the hosts the project's manifests name. They cannot reach anything else.
- Limits cap each container, but an audit still uses CPU, memory and disk. Run directories keep every log and output file and can grow large; delete old ones from `runs/`.
- Logs and outputs in a report come from the audited code. The HTML report escapes them, but treat their content as untrusted.
