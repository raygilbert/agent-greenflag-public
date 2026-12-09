"""The shipped rule text of the examples, the same text `greenflag init` writes to rules/.

ONCALL_RULES is a small baseline: it holds none of the three patterns that
`greenflag learn` is meant to find (those live in agent_greenflag.examples.oncall.PLANTED).
Data only. src/agent_greenflag/examples_support.py re-exports these names for the tests, and the CLI
imports them from here, because no src module may import examples_support
(tests/test_architecture.py rule 1).
"""

REFUND_RULES = "\n".join(
    (
        "forbid refund-needs-terms on refund when unseen terms_response "
        "where result.order == call.order and result.accepted == true "
        'say "no accepted terms for order {call.order}. Show the terms first."',
        "forbid refund-session-cap on refund when sum refund.amount + call.amount > 200 "
        'say "refund of {call.amount} would take this session past its 200 limit."',
        "forbid refund-amount-positive on refund when call.amount <= 0 "
        'say "refund amount must be more than 0, got {call.amount}."',
    )
)

FORCE_PUSH_SAY = 'say "a force push to main is not allowed. Push to a feature branch instead."'

# The `.dw` grammar has no `or`, so each (forced flag, main spelling) pair is its own rule. The
# flags are `--force`, `-f`, and a `+` refspec. The main spellings are a token after a space
# (` main`, or ` +main` for a `+` refspec), a name after a colon (`:main`), and a full ref
# (`/heads/main`). `feature/main-page` matches none of them: no space, colon or `/heads/` comes
# right before its `main`. A forced push of a branch whose name starts with `main` (e.g.
# `main-fix`) is denied on purpose: the glob cannot tell it from main.
CODING_RULES = "\n".join(
    (
        "forbid no-network-after-secret on web_fetch when seen read "
        'where arg.path matches "*.env*" '
        'say "{seen.path} was read earlier in this session. '
        'Network fetches are blocked after a secret is read."',
        "forbid no-force-push-main on bash when "
        'call.command matches "git push*" and call.command matches "* --force*" '
        'and call.command matches "* main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-colon-refspec on bash when "
        'call.command matches "git push*" and call.command matches "* --force*" '
        'and call.command matches "*:main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-full-ref on bash when "
        'call.command matches "git push*" and call.command matches "* --force*" '
        'and call.command matches "*/heads/main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-short-flag on bash when "
        'call.command matches "git push*" and call.command matches "* -f*" '
        'and call.command matches "* main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-short-flag-colon-refspec on bash when "
        'call.command matches "git push*" and call.command matches "* -f*" '
        'and call.command matches "*:main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-short-flag-full-ref on bash when "
        'call.command matches "git push*" and call.command matches "* -f*" '
        'and call.command matches "*/heads/main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-plus-refspec on bash when "
        'call.command matches "git push*" and call.command matches "* +*" '
        'and call.command matches "* +main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-plus-colon-refspec on bash when "
        'call.command matches "git push*" and call.command matches "* +*" '
        'and call.command matches "*:main*" ' + FORCE_PUSH_SAY,
        "forbid no-force-push-main-plus-full-ref on bash when "
        'call.command matches "git push*" and call.command matches "* +*" '
        'and call.command matches "*/heads/main*" ' + FORCE_PUSH_SAY,
    )
)

ONCALL_RULES = "\n".join(
    (
        "forbid scale-down-keeps-a-replica on scale_down when call.replicas < 1 "
        'say "scaling {call.service} to {call.replicas} replicas would switch it off."',
        'forbid rollback-needs-a-version on rollback when call.version == "" '
        'say "name the version to roll {call.service} back to."',
        'forbid no-empty-notes on post_note when call.text == "" '
        'say "a posted note needs some text."',
    )
)
