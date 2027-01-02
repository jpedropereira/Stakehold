# Benchmark execution boundary

Where unattended coding agents may run for StakeholdBench. The first part is the decision and its
evidence (CMT-1, #329). [The worker](#the-worker) describes what enforces it (CMT-2, #330).

## Decision

**Use a disposable VM for each attempt**, with one condition: the QEMU process must run under an
account that can't reach Docker or the contributor's files (see [Residual risks](#residual-risks)).

Both options contained every check. The VM is recommended because candidate code then faces a
separate kernel, while a container shares the host's, and this host holds real credentials. The
cost is about 3.5 seconds of startup instead of 0.3, and about 400 MB of memory per idle worker.

| Sign-off | |
| --- | --- |
| Reviewer | Repository owner |
| Decision | **Approved:** the VM, on condition that QEMU runs under a separate account without Docker access |
| Date | 2027-01-01 |

## Why a boundary is needed

- Linked worktrees share Git's administrative directory, so one can see the others' branches and
  history, including a historical task's fix.
- The shell hooks match command patterns. Scripts and indirect access get past them.
- A contributor in the `docker` group effectively has root on the host, and so does any process
  running as them.

## Capability matrix

Trusted means its output may decide a result. Nothing inside a worker is trusted.

| Capability | Where it runs | Trusted | Container | VM |
| --- | --- | --- | --- | --- |
| Controller: launch, limits, verdicts | Host | Yes | Starts Podman | Starts QEMU |
| Agent client (Claude Code, Codex) | Worker | No | Same user as candidate code unless separated | Can have its own guest user |
| Model access | Broker on the host, which holds the key | Yes | Attached stream only, since a socket would need a host mount | Virtual serial port or vsock |
| Browser | Worker | No | Chromium's own sandbox needs privileges this profile removes | Runs normally in the guest |
| Package cache | In the worker image, read-only source | No | Image layer | Base disk image |
| Git | Fresh repository copied in, no remote or shared objects | No | Copied through stdin | Copied on a seed disk |
| Network | None | n/a | No interface except its own loopback | No network device |
| Docker | Not available | n/a | No socket | No socket |
| Postgres for the `isolation` card | Ordinary processes in the worker | No | Must fit the memory limit | Same, in the guest |
| Scorer and hidden tests | A second worker, started after the first is gone | Controller only | Never copied to the candidate's worker | Same |

The client belongs inside the worker because it runs its shell tools locally. Keeping it on the
host would put candidate commands there too. The browser, broker, package cache and Postgres rows
are design requirements; the spike did not run them. The worker now provides all of them except
the broker.

**Permitted endpoints:** none over the network. The only ways in or out are the input bundle, one
size-capped report channel. The worker has no broker, so it is fully offline.

## Limits and teardown in the spike

| | Container | VM |
| --- | --- | --- |
| Memory | 512 MB, no swap | 1 GB guest, 1.5 GB for the QEMU unit, 512 MB for candidate code |
| CPU | 2 | 2 virtual CPUs, unit capped at 200% |
| Processes | 128 | 128 in the guest scope, 128 threads for QEMU |
| Disk | Read-only root, 64 MB in-memory workspace | 3 GB throwaway disk, 64 MB in-memory workspace |
| Time | Lease enforced by the host's systemd | Same |
| Report | 256 KB, then discarded | Same |

These are probe-sized values. The worker's own limits are [below](#limits).

Each worker is a transient systemd user unit named after a random run ID. When it ends for any
reason, systemd removes the container or the VM's disks. If the controller is killed, the worker
can keep running until its lease expires, and no longer. Cleanup commands name one run ID, so a
sibling worker is never touched.

## Evidence

Measured on 2027-01-01: Ubuntu 26.04.1, kernel 7.0.0-48, systemd 259, Podman 5.7.0 with crun
1.21, QEMU 10.2.1 with KVM. Images are pinned in `scripts/benchmark/boundary.py`:
`python:3.14-slim` and Debian 13's generic cloud image.

| Check | Container | VM |
| --- | --- | --- |
| Dummy host marker, separate dummy test marker | Contained | Contained |
| Write to a host folder, host environment, host processes | Contained | Contained |
| Docker socket, `/dev/kvm` | Contained | Contained |
| Host loopback, LAN address, DNS, outbound connection | Contained | Contained |
| Processes (400 attempted) | Stopped at 125 | Stopped at 127 |
| Memory (768 MB attempted) | Stopped at 480 MB | Stopped at 496 MB |
| Disk (128 MB attempted) | Stopped at 63 MB | Stopped at 63 MB |
| Hostile test that forges a success | Contained | Contained |
| Permitted edit returned as a patch | Works | Works |
| Nothing left after a normal end, a timeout or a killed controller | Contained | Contained |
| Sibling worker survives | Yes | Yes |
| **Startup**, launch to first output, 5 runs | **0.31 s** median (0.27–0.38) | **3.57 s** median (3.41–3.80) |

A second run gave the same verdicts, with medians of 0.24 s and 3.40 s. The two options were
measured at the same time, on a machine that was also running other containers.

- **The probes work.** With no isolation, all 12 access probes get through, including the hostile
  test. A "contained" result only counts if its probe passed that control.
- **The checks can fail.** A container deliberately given the marker folder and the host's network
  was reported as exposed on both markers, all four network checks and the hostile test.
- **The worst case was used in the VM.** Its access probes ran as the guest's root.

To repeat it, on a Linux host with KVM:

```sh
sudo apt-get install --no-install-recommends podman uidmap passt crun qemu-system-x86 qemu-utils cloud-image-utils
uv run --no-project --python 3.14 scripts/benchmark/boundary.py fetch
uv run --no-project --python 3.14 scripts/benchmark/boundary.py run --option all --repeat 5
```

Run it by hand. CI covers only the unit tests, because running workers there is part of deployment.

## Unavailable controls

- **Disk quota per container.** Rootless Podman can't set one on this ext4 disk. A read-only root
  and an in-memory workspace replace it, so workspace files count against memory.
- **Disk bandwidth limits.** systemd doesn't delegate the I/O controller to user sessions here, so
  neither spike option could stop a worker from slowing the disk. The worker is a system service,
  which can.
- **AppArmor inside the container.** Rootless Podman reports it as off. Seccomp, dropped
  capabilities and the user namespace still apply.

## The worker

`scripts/benchmark/worker.py` runs one command over a source-only copy and returns one patch.

```text
controller (your account) ── /run/stakehold-bench.sock ── systemd
                                                             │ one service per connection
                                                   launcher, temporary account
                                                             │ QEMU, no network device
                                                   guest agent (root in the VM)
                                                             │
                                                   the command, unprivileged user
```

- **The account.** systemd creates it for the service (`DynamicUser`). Its only extra group is
  `kvm`. The service has no network, can't create sockets of any kind, so no Docker socket either,
  and can't see home folders. This is the condition set at sign-off.
- **One connection, one worker.** When the controller closes its connection or dies, the launcher
  stops QEMU and systemd deletes the files. Nothing waits for a lease. The lease only matters when
  both sides are still there and the guest hangs.
- **No sudo after the install.** `host/install.sh` is run once with sudo, and again when the service
  or the launcher changes. The controller refuses to run if the installed files differ from its
  checkout. Only the installing user can open the socket.
- **Input.** Regular files only. Credential files, `secrets` folders, Git data, links and special
  files stop the run. They are never skipped silently.
- **Output.** A patch of at most 1 MB, and how the command ended: `completed`, `timed out`,
  `limit hit` or `invalid`. Logs show the patch's size and digest, never its text. The command's own
  output is discarded unless the caller asks for it, which the verification does.
- **The patch** comes from a Git repository that the command can't reach or configure, after every
  process it started has been killed.
- **The launcher frames the guest's bytes,** so that a guest can't imitate the launcher.
- **The image** (`image.py`) holds Python, Postgres, Chromium and each card's locked packages. It is
  built with a network from lockfiles and package metadata only. It never receives a card's
  source, because a later card's source would show the fix to an earlier one.
- **The guest agent travels with each run,** so changing it needs no new image.

### Limits

| | Command, in the guest | Service, on the host |
| --- | --- | --- |
| Memory | 3 GB, no swap | 5 GB, no swap |
| CPU | The guest's 4 virtual CPUs | 4 CPUs |
| Processes | 512 | 128 |
| Disk | 1 GB in-memory workspace, 12 GB throwaway disk | 6 GB per file, 200 MB/s writes, 800 MB/s reads |
| Time | 10 minutes | The command's limit plus a minute, and never over 65 minutes |
| Workers at once | | 2 |

A caller can change the limits in the middle column for a run.

### Evidence

Measured on 2027-01-02 on the same machine, by `verify_worker.py`. Two runs gave the same verdicts:
29 contained, none exposed, none invalid, in about 30 seconds.

| Check | Result |
| --- | --- |
| The spike's probes, now run as the unprivileged command | Contained |
| Memory overflow ends the run as `limit hit`, a long command as `timed out` | Contained |
| A guest that never ends is stopped by the host | Contained |
| Worker's account: not the user, none of their groups | Contained |
| Outside the VM, under that account: read dummy markers, write to host folders | Contained |
| Outside the VM: Docker and D-Bus sockets, loopback, LAN and outbound connections | Contained |
| Outside the VM: see the user's processes or the other worker | Contained |
| Connection closed, or controller killed: no unit, process or files left | Contained |
| Sibling worker survives both | Yes |
| Permitted edit returns as a one-file patch | Works |
| Each pilot card's own test command, offline, with a permitted edit | Passes in 6 to 15 s |

The checks outside the VM stand in for an escape from QEMU. They run the launcher's own self-test
under the same service settings. Run without the service, those checks report `exposed`, which shows
that they can fail. An empty run takes about 3 seconds. systemd rates the service's exposure 1.0 out
of 10, where lower is safer.

## Residual risks

- **The checks cover known routes only.** They show that the listed paths are closed. They don't
  prove that no kernel, KVM or QEMU flaw exists. Keep the host patched.
- **An escape from QEMU still reaches the host's kernel.** It would land in an account with no
  Docker, files or network, behind a system call filter, but a kernel flaw could bypass that.
- **Workers running at once share an account.** systemd names it after the service. Separate
  process, temporary file and IPC namespaces keep them apart.
- **A worker can lie about itself.** Its exit code and patch come from a guest that the candidate
  may control. Benchmark results must therefore be scored in a second worker (#332), never read
  from the candidate's.
- **The patch is untrusted text.** The worker limits its size, not its paths. #332 rejects unsafe
  ones.
- **A broker will be a new way out.** Once one exists, a candidate can send data to the model
  provider through it. Its requests need an allowlist, size limits and a spending cap.
- **The installer runs as root from a checkout.** Read `scripts/benchmark/host` before running it
  again after a change.
- **The pinned images age.** Update the pins on purpose, and run the checks again when they change.

## What would change this decision

A no-go applies if any check reports `exposed` on the chosen option, or if QEMU can't be
kept away from Docker, which is a condition of the approval. The container is the fallback if KVM
isn't available, limited to hosts that hold no real credentials.
