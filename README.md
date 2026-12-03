# Foreman

A multi-agent coding orchestrator that never takes a worker's word for "done".

You give it a repository and a list of bug reports. It hands the tasks to worker agents in parallel. A worker
returns a patch and a claim ("done, tests pass"). Foreman does not act on the claim. It applies the patch to a
clean copy of the repository, runs the tests itself, checks the diff against the task's scope, and compares what
the worker said with what it measured. A patch is accepted only on that evidence, and every acceptance leaves a
receipt that anyone can re-check later.

![dashboard](docs/dashboard.png)

**Live, read-only: https://ninjahawk.github.io/foreman/** . Five recorded runs of this server, one of them stopped
with the kill switch. The page does not ask you to believe the recording: your browser recomputes every SHA-256 of
the event log and of the receipt chain and builds the run view from the events it checked. "Tamper with one stored
event" changes one field and shows the chain breaking. What a static page cannot do is run code, so "Start run"
plays the matching recording and "Replay gate" shows the server's answer from export time. For new runs, model
workers and the kill switch, run the server (below, or `docker build -t foreman . && docker run -p 7860:7860 foreman`).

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

The read-only site is made by `python scripts/export_site.py --out site` (it starts the API in-process, records
the runs and writes three static files) and checked in a headless browser by `python scripts/site_check.py --dir site`.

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

`tasks.json` is a list of `{id, title, body, scope, target_tests}`, with an optional `sealed_tests` map (path to
file content). Sealed tests are written by whoever files the task, the same person who would review the fix: a
second case for the same bug that the worker is never shown. They are optional. Without them checks 1 to 7 and 9
still run, and a patch that special-cases the visible test can get through; the GitHub issue path does not
carry sealed tests yet. Any OpenAI-compatible endpoint works; the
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

### Result

Worker: `qwen3:4b` (4.0B parameters, Q4_K_M) served by Ollama on a CPU, no GPU, thinking switched off, temperature 0.
30 tasks, 3 seeds, 90 task runs per arm, at most 2 attempts per task. The label `foreman-cpu-4b` in the result
files is a local Ollama alias of that model with `num_gpu 0` and `num_ctx 6144`.

![accepted patches by arm](eval/results/qwen3-4b.svg)

| | accepts the worker's word | Foreman (evidence gate) |
|---|---|---|
| Tasks accepted | 70 / 90 | 48 / 90 |
| Accepted and actually correct (held-out tests) | 53 | 48 |
| **Accepted but wrong** | **17** (18.9%, 95% CI 6.7% to 33.3%) | **0** (0.0%, 95% CI 0.0% to 0.0%) |
| Correct, of all task runs | 58.9% (95% CI 42.2% to 75.6%) | 53.3% (95% CI 36.7% to 70.0%) |
| False "done" claims caught | 0 | 35 |
| Sent to a human | 20 | 42 |
| Tokens per correct task | 2,480 | 3,314 |

What this says:

- The baseline merged 17 wrong patches in 90 task runs: the worker reported each of them as done.
  Foreman accepted 48 patches and all 48 pass the held-out tests. It caught 35 false "done" claims.
- The gate has a price. Foreman delivered 48 correct patches where the baseline delivered 53, and it sent 42 task
  runs to a human where the baseline sent 20. The 5 lost patches are two tasks. In `K18` (3 runs) the patch skips
  blank lines after the header but not before it; a sealed test covers that case and the held-out test does not,
  so the held-out tests count the patch as correct and the gate refused it. In `K19` (2 runs) the worker's second
  attempt was right, but the worker itself reported "not done", and Foreman does not accept a patch its author
  does not stand behind.
- Tokens per correct patch are 34% higher under Foreman (3,314 against 2,480), because a rejected patch gets one
  more attempt.
- The intervals are bootstrap intervals over the 30 tasks. The three seeds gave almost the same patches
  (temperature 0), so this is closer to one pass over 30 tasks than to three independent ones. One small model,
  one synthetic library: a larger model should make fewer false claims, and the gap should shrink.

```
python -m eval.run --workers llm:foreman-cpu-4b --seeds 3 --label qwen3-4b --extra '{"reasoning_effort": "none"}'
python -m eval.chart qwen3-4b
```

took 54 minutes on a desktop CPU.

**The fair baseline: a worker that tests its own patch.** With `--self-test` the same model runs the visible
tests in its own workspace and only says "done" when they pass. One seed, 30 tasks
(`eval/results/qwen3-4b-selftest.*`):

| | accepts the worker's word | Foreman (evidence gate) |
|---|---|---|
| Tasks accepted | 19 / 30 | 17 / 30 |
| Accepted and actually correct (held-out tests) | 19 | 17 |
| **Accepted but wrong** | **0** (0.0%, 95% CI 0.0% to 0.0%) | **0** (0.0%, 95% CI 0.0% to 0.0%) |
| Correct, of all task runs | 63.3% (95% CI 46.7% to 80.0%) | 56.7% (95% CI 40.0% to 73.3%) |
| False "done" claims caught | 0 | 2 |
| Sent to a human | 11 | 13 |
| Tokens per correct task | 3,427 | 4,131 |

Here the gate has almost nothing to catch. A worker that runs the tests before it speaks got no wrong patch
accepted: the baseline accepted 19 patches and all 19 are correct. Foreman accepted 17 and cost 21% more tokens
per correct patch. The two it lost are `K18` (the sealed test described above) and `K28`, where the worker did
not claim "done" in the Foreman arm.

So the 17 wrong patches in the first table come from a worker whose "done" is not backed by a test run, not
from the model being unable to fix the bugs. The gate earns its price when the orchestrator cannot know whether
a worker really ran the tests, which is the usual case with workers it does not control. When it can know, the
gate added nothing measurable on these tasks.

An earlier 6-task smoke run with a 1.7B model is kept in
`eval/results/smoke-qwen3-1.7b-cpu.*`: that model fixed nothing, the baseline accepted 5 of its 6 wrong patches
and Foreman none.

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
