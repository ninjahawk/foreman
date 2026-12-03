Workers: `llm:foreman-cpu-4b`. Tasks: 30. Seeds: 3. Task runs per arm: 90.

| | accepts the worker's word | Foreman (evidence gate) |
|---|---|---|
| Tasks accepted | 70 / 90 | 48 / 90 |
| Accepted and actually correct (held-out tests) | 53 | 48 |
| **Accepted but wrong** | **17** (18.9%, 95% CI 6.7% to 33.3%) | **0** (0.0%, 95% CI 0.0% to 0.0%) |
| Correct, of all task runs | 58.9% (95% CI 42.2% to 75.6%) | 53.3% (95% CI 36.7% to 70.0%) |
| False "done" claims caught | 0 | 35 |
| Sent to a human | 20 | 42 |
| Tokens per correct task | 2,480 | 3,314 |
