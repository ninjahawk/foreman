Workers: `llm:foreman-cpu-4b`. Tasks: 30. Seeds: 1. Task runs per arm: 30.

| | accepts the worker's word | Foreman (evidence gate) |
|---|---|---|
| Tasks accepted | 19 / 30 | 17 / 30 |
| Accepted and actually correct (held-out tests) | 19 | 17 |
| **Accepted but wrong** | **0** (0.0%, 95% CI 0.0% to 0.0%) | **0** (0.0%, 95% CI 0.0% to 0.0%) |
| Correct, of all task runs | 63.3% (95% CI 46.7% to 80.0%) | 56.7% (95% CI 40.0% to 73.3%) |
| False "done" claims caught | 0 | 2 |
| Sent to a human | 11 | 13 |
| Tokens per correct task | 3,427 | 4,131 |
