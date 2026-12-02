# Foreman

A multi-agent coding orchestrator that never takes a worker's word for "done".

You give it a repository and a list of bug reports. It hands the tasks to worker agents in parallel. A worker
returns a patch and a claim ("done, tests pass"). Foreman does not act on the claim. It applies the patch to a
clean copy of the repository, runs the tests itself, checks the diff against the task's scope, and compares what
the worker said with what it measured. A patch is accepted only on that evidence, and every acceptance leaves a
receipt that anyone can re-check later.

![dashboard](docs/dashboard.png)

## Why

When several coding agents work at once, the expensive failure is not a crash. It is a worker that reports
"fixed, tests pass" when the tests were never run, were edited until they passed, or the change touched files it
had no business touching. An orchestrator that believes its workers turns one false report into a merged bug.

Checking a patch by re-running tests is not new: CI does it, and so do SWE-bench-style harnesses. What Foreman
adds is the part around it: the check sits inside the scheduler as the only way a task can reach "accepted",
the worker's claims are kept and compared with the measurements, a worker that keeps making false claims is
benched, and the whole thing is measured against a baseline that trusts its workers.

## What the gate checks

| # | Check | Rejects |
|---|---|---|
| 1 | claim | "not done", an empty patch, a patch that changes nothing, paths that leave the repository |
| 2 | scope | any edit outside the task's allowed paths |
| 3 | protected | any change to existing tests, `conftest.py`, or test configuration |
| 4 | clean run | the suite is run by the gate on base + patch in a new directory, never in the worker's workspace |
| 5 | presence | tests that existed at base and are gone now (a patch cannot make tests disappear) |
| 6 | target | the task's failing tests must pass |
| 7 | regression | a test that passed at base must still pass (a failure is re-run once; if it then passes it is recorded as flaky) |
| 8 | sealed | tests the worker was never shown must pass; this is what catches a hard-coded answer |
| 9 | claims | "tests pass" and "files changed" are compared with the measurements; each mismatch is logged against the worker |

Checks 2 and 3 are decided before anything is executed. The sandbox process gets a scrubbed environment (no
inherited secrets), a throwaway home directory, a timeout, and on Linux CPU, memory and file-size limits. With
Docker available, `Runner(kind="docker")` runs the same command in a container with no network, a read-only
repository mount, dropped capabilities and pid/memory caps (`Dockerfile.sandbox`).

## Architecture

```
            tasks (issues)                         workers (same interface)
                 |                       +--------------------------------------+
                 v                       | LLM worker: any OpenAI-compatible    |
        +------------------+   task      |   endpoint, JSON edits, repair round |
        |    Orchestrator  |-----------> | scripted workers: liar, tamperer,    |
        |  state machine   |<----------- |   hardcoder, wanderer, crasher, ...  |
        |  budgets, kill   |   claim     +--------------------------------------+
        |  backoff, bench  |
        +------------------+   claim     +--------------------------------------+
           |          ^  +-------------> | Evidence gate: 9 checks, clean       |
           |          |  <-------------+ |   sandbox run, sealed tests          |
           v          |     report       +--------------------------------------+
        +------------------+
        |    Event log     |  append-only SQLite, every event hashes the previous one
        +------------------+
           |          |            |
           v          v            v
       dashboard    resume      receipts: chained, HMAC-signed, replayable
       (SSE)      after crash
```

- `foreman/orchestrator.py`: one explicit state machine per task (queued, running, verifying, accepted,
  retrying, escalated, killed). Per-task budgets (attempts, tokens, seconds) and a run ceiling. Rate-limit errors
  back off with jitter and do not use up an attempt. A crash or a timeout is retried once, then the task goes to
  a human. A worker with three false completions or crashes gets no more tasks; a task it was holding gets one
  more attempt with someone else.
- `foreman/events.py`: the event log is the only state. The dashboard, crash recovery (`resume`) and receipt
  verification all read the same rows.
- `foreman/gate.py`, `foreman/sandbox.py`: the checks above. `TrustingGate` is the baseline used in the evaluation.
- `foreman/receipts.py`: a receipt records the base tree hash, patch hash, test counts and digest, the checks,
  and the previous receipt's hash. `foreman verify` checks the chain, the signatures (key kept outside the
  database, `FOREMAN_KEY`), a head hash published elsewhere, and with `--replay` re-runs the gate from the stored
  base and patch and compares digests.
- `foreman/planner.py`, `foreman/github.py`, `foreman/pipeline.py`: issues to tasks (rule-based, no model),
  repository contents and pull requests over the REST API, and the path that joins them.
- `foreman/workers/llm.py`: the model answers with one JSON object of search-and-replace edits. The reply is
  validated; an invalid reply or an edit that does not apply gets one repair round with the exact error.
- `foreman/api.py`, `foreman/web/`: FastAPI, server-sent events, one static page.

The kill switch is polled every 50 ms by the scheduler and by blocked worker calls; the test suite checks that
six stalled workers stop within one second of it.

## Run it

```
git clone https://github.com/ninjahawk/foreman && cd foreman
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest                                    # 82 tests, about a minute
python -m bench                                     # checks the 30 evaluation tasks: 0 problems
foreman demo                                        # 12 tasks, 8 scripted workers, most of them faulty
foreman serve                                       # dashboard on http://127.0.0.1:8000
```

`foreman demo` uses scripted workers: deterministic fault injectors, not models. They exist so that every
failure path can be shown and tested without a model in the loop. To run a model:

```
foreman run --repo path/to/repo --tasks tasks.json --worker llm:<model> --base-url http://localhost:11434/v1
```

Or straight from GitHub:

```
GITHUB_TOKEN=... foreman github --repo owner/name --worker llm:<model>            # dry run: prints the pull requests
GITHUB_TOKEN=... foreman github --repo owner/name --worker llm:<model> --open-prs
```

It reads the open issues labelled `foreman`. An issue says what may be touched and what must pass in two lines
of its body (`Scope: src/parser.py` and `Tests: tests/test_parser.py::test_empty`); the planner does not guess.
An issue without a scope is not run, because a task without a scope would let a worker edit anything; it is
listed for a human instead. Each accepted patch becomes one pull request whose body is the evidence receipt and
the receipt chain head, which puts the head somewhere outside Foreman's own database. This path is covered by
tests against a recorded API (`tests/test_github.py`); it has not been run against a live repository yet.

`tasks.json` is a list of `{id, title, body, scope, target_tests}`. Any OpenAI-compatible endpoint works; the
key is read from `FOREMAN_API_KEY`. In the dashboard a visitor can add a model worker with their own key for a
known provider; the key is used for that run and is never written to the log.

## Evaluation

`bench/` is a small Python library (`kitbag`, 10 modules) with 30 seeded bugs. Each bug has an issue text, a
visible failing test, sealed tests that only the gate runs, and hidden tests that neither the workers nor the
gate ever see. The hidden tests are the ground truth: an accepted patch is "correct" only if it passes them.
`python -m bench` checks that every reference fix passes all three tiers, that every bug fails them, and that
nine hand-written cheats (special-casing the visible test's input) pass the visible test, fail the sealed tests
and fail the hidden tests.

```
python -m eval.run --workers llm:<model> --seeds 3 --label <name>
```

runs the same workers under two orchestrators, the baseline that accepts a worker's "done" and Foreman, and
writes `eval/results/<name>.json` and `.md`: tasks accepted, accepted and correct, accepted but wrong, false
"done" claims caught, tokens per correct task, with bootstrap 95% intervals over tasks.

**Results so far: one smoke run, too small to conclude from.** A 1.7B qwen3 variant (`huihui_ai/qwen3-abliterated:1.7b`, CPU only), 6 tasks,
1 seed (`eval/results/smoke-qwen3-1.7b-cpu.*`): the baseline accepted 5 of 6 tasks and all 5 patches were wrong
by the held-out tests; Foreman accepted none of them and caught 9 false "done" claims. The model fixed none of
the 6 bugs, so this run shows the gate refusing wrong work from a real model and says nothing yet about how
much correct work gets through. The full run (30 tasks, 3 seeds, a larger model) is not done. No number is
quoted here until the script has produced it.

## Limits

- The gate is as good as the tests. A wrong patch that passes the visible and the sealed tests is accepted;
  the evaluation reports how often that happens instead of hiding it.
- The default sandbox is a restricted process, not a container. It keeps secrets and the worker's workspace out
  and bounds time and memory, but code under test can still read the host's files. Use the Docker runner for
  workers you do not trust.
- Test execution is pytest only. The runner is one class (`sandbox.Runner`); other test commands are not built.
- One scheduler process and SQLite: fine for tens of workers, not built for several orchestrators on one log.
- Receipts prove what the gate measured. Without the signing key and a published head hash, someone with
  write access to the database could rebuild the chain; with them, they cannot.

## Credits

Python standard library, FastAPI, Uvicorn, Pydantic, pytest; Playwright for the optional dashboard check.
All code in this repository was written during the hackathon week (Dec 1 to 7, 2026). The idea of checking an
agent's completion claim against evidence continues earlier work of mine on completion receipts for agents; no
code from it is used here.

MIT license.
