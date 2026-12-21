# Security policy

agent-greenflag is a guardrail, so a way for an agent to get past a rule that should stop it is a security bug, not an ordinary one.

## Report a vulnerability privately

Please do not open a public issue for a bypass. Use GitHub's private reporting instead: on this repository's Security tab, choose **Report a vulnerability**. Include the rules file, the call or trace that got through, the agent-greenflag version and how you ran it (hook, MCP proxy or Python library).

You should get a first answer within a week. A fix ships in the next release, and the changelog credits you unless you ask not to be named.

## What counts

- A call that a rule should deny but the hook, the MCP proxy or the library allows.
- A way to make the gate fail open: an error, input or file that leads to an allow instead of a deny.
- `check` reporting a property as proved when a counterexample exists within the depth it checked.
- Reading or writing files outside the workspace through a trace, rule or interventions file.

The README's [Limits](README.md#limits) section lists gaps that are already known, such as shell reads of secrets and unmapped tools. A new way around one of those is still worth reporting.

## Supported versions

Only the latest release gets fixes while agent-greenflag is before 1.0.
