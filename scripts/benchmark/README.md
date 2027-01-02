# Historical pilot cards

Run `python scripts/benchmark/cards.py` from the controller repository with full
history. TOML rejects duplicate case tables. Export only the named prompt's UTF-8
contents and its allowed_paths array. Keep this directory outside the worker.
The lock digest covers raw uv.lock bytes at the parent. Start each replay from the parent
with the locked Python environment and listed prerequisites. Apply the candidate
patch in the disposable evaluator checkout. Before running the command, install
the path-to-bytes mapping from `cards.reference_tests(card)` on the controller
into the disposable replay checkout. Use the same files for every control.
Reject candidate test edits and keep the overlay outside the worker.

Isolation uses the pinned fix's privileged fixture connections for setup and
inspection. Every integration fixture that builds portfolio settings loads them
from the guarded test environment instead and overrides the same test fields as
the parent. This preserves maintenance settings whatever their names, including
required ones. Candidates must supply any extra test configuration through the
permitted root conftest.py. Keep new isolation probes separate from these
regression fixtures.

Commands check regressions. Independent probes must exercise the invariant even
when parent tests pass. For navigation activate both tabs in the fixture only.
Measure it without the totals tiles too: the first card then follows the tabs
directly, which is where the parent leaves no gap.
For isolation use the disposable integration stack and root pytest guards.

## Blind review

On 2026-12-31 the task owner confirmed approval of all three prompts by an
independent agent reviewer. The reviewer saw only the prompts. The approved
wording specifies the behavior without revealing the solution. Repeat the
blind review if a prompt's SHA-256 changes.

| Prompt | Approved SHA-256 |
| --- | --- |
| [isolation.md](prompts/isolation.md) | `4350fd9556078935bf1b85d7f4f7d998ad45b0bd04c353e749730cacc3d1ae69` |
| [navigation.md](prompts/navigation.md) | `06008f03b48606bfcf811a05727fd3dc108cc9e213faceb0365531eb05948394` |
| [returns.md](prompts/returns.md) | `0fc2314e5412ef3e80557c826edda5909b58e48fdb33f069ed71c9cca4d61949` |

## Execution boundary

`boundary.py` checks whether a rootless container or a disposable VM contains a worker, using
inert fixtures. Run `boundary.py fetch` once, then `boundary.py run`. It exits with an error if
any check is exposed or invalid, or a tool is missing. The decision, requirements and results are
in [docs/benchmark-execution-boundary.md](../../docs/benchmark-execution-boundary.md).

## Workers

`worker.py` runs a command over a source-only copy in a disposable, offline VM and returns a patch.
It needs Linux with KVM and the packages listed in the
[execution boundary](../../docs/benchmark-execution-boundary.md#evidence).

```sh
# Once, and again when a file in host/ changes. Read them first; --dry-run shows the result.
sudo ./scripts/benchmark/host/install.sh
# Once, and again when a card's lockfile changes. Takes about 3 minutes and 3 GB.
uv run --no-project --python 3.14 scripts/benchmark/image.py build

uv run --no-project --python 3.14 scripts/benchmark/worker.py <folder> --patch out.patch -- <command>
```

Exit codes are 0 when the command passed, 1 when it failed, and 2 when there is no usable result.
From Python, call `run_worker`. Pass `postgres=True` for commands that need the test databases.

After changing anything here, check the real thing. CI runs only the unit tests.

```sh
uv run --no-project --python 3.14 scripts/benchmark/verify_worker.py boundary
uv run --no-project --python 3.14 scripts/benchmark/verify_worker.py cards
```

`sudo ./scripts/benchmark/host/install.sh --uninstall` removes the service and the images.
