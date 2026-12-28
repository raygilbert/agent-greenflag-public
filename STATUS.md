# Implementation status for the first six reports

Reviewed against 0.3.2 on December 27, 2026. All six reports are closed. The table distinguishes the changes available in the release from work that remains.

| Report | Behavior verified in 0.3.2 | Scope and evidence |
| --- | --- | --- |
| [1. Result arrival order](https://github.com/raygilbert/agent-greenflag/issues/1) | Replay denies the early refund with the same rule as the live gate and allows a later refund after acceptance. | [Arrival tests](tests/test_result_arrival_order.py) cover concurrent calls and reversed completions. Version 1 traces cannot reconstruct missing arrival times. |
| [2. Successful prerequisites](https://github.com/raygilbert/agent-greenflag/issues/2) | Rules can require completion, successful execution and a separate business decision. | [Outcome tests](tests/test_outcomes.py) cover failed, pending and successful lookups. Outcome predicates are unsupported by the solver. |
| [3. Runtime validation](https://github.com/raygilbert/agent-greenflag/issues/3) | Strict mode rejects invalid calls before dispatch and prevents invalid results from authorizing later actions. | [Strict runtime tests](tests/test_strict_runtime.py) cover Python, hooks and MCP. Enable it explicitly. Validation cannot reverse a completed action. |
| [4. Legitimate workflows](https://github.com/raygilbert/agent-greenflag/issues/4) | A blanket refund prohibition triggers a reachability warning. Both that prohibition and a $1 cap fail the positive $50 scenario. | [Reachability](tests/test_check_reachability.py) is advisory. Use [policy scenarios](tests/test_policy_tests.py) for required outcomes. |
| [5. Trace privacy](https://github.com/raygilbert/agent-greenflag/issues/5) | New gate trace folders and files use owner-only permissions on POSIX. | [Trace tests](tests/test_result_arrival_order.py) cover permissions. Field minimization, automated retention and independently verifiable exports remain outstanding. |
| [6. Session storage](https://github.com/raygilbert/agent-greenflag/issues/6) | Results append to the log. Repeated reads can reuse a session reader. | [Reader tests](tests/test_result_arrival_order.py) cover replacement, rewrites and interrupted writes. A measured I/O benchmark remains outstanding. Rules scanning full history may still get slower as sessions grow. |
