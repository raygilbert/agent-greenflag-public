# Contributing to Agent Greenflag

[Open an issue](https://github.com/raygilbert/agent-greenflag/issues/new/choose) to report a problem, suggest a feature, propose an evaluation or improve the documentation. Public pull requests are disabled, including for small fixes. You can still inspect, fork and test the [Apache 2.0 licensed source](LICENSE).

## Report security concerns privately

If a rule fails to block a call, an error allows an action, or a proof appears incorrect, [report it privately](https://github.com/raygilbert/agent-greenflag/security/advisories/new). See [SECURITY.md](SECURITY.md) for other examples. If you are unsure, start privately.

## Make a report useful

Search [existing issues](https://github.com/raygilbert/agent-greenflag/issues) first. Use synthetic data. Keep credentials, personal information, customer data and production traces out of reports.

- **Bugs and integrations**. Include versions, how you ran Greenflag, the smallest reproducible example and the expected and actual results.
- **Features**. Describe the workflow, the limitation and what a successful outcome would look like.
- **Evaluation scenarios**. Give the rule, an ordered sequence of tool calls and the expected decision at each step. Include a legitimate workflow that should still succeed.
- **Documentation**. Link to the page and identify the confusing passage or missing example.

## How changes ship

Greenflag decides which actions an agent may take. Maintainers review reports and implement accepted changes in a private working repository so every change follows the same review and verification process. The public repository contains the released source. When a report leads to a release, maintainers link the issue to the release and credit the reporter unless they prefer to remain anonymous.
