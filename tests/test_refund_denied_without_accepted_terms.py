"""STORY-001: Refund denied without accepted terms.

Activated by T5 (gate core). Imports are lazy so collection does not depend on the example module.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest


def _decide(history: list[dict[str, Any]], call: dict[str, Any]) -> Any:
    # Real gate with the refund example's rules loaded.
    refund_gate = importlib.import_module("agent_greenflag.examples_support").refund_gate

    return refund_gate().decide(history, call)


def _terms(order: int, accepted: bool = True) -> dict[str, Any]:
    return {"tool": "terms_response", "args": {}, "result": {"order": order, "accepted": accepted}}


def _refund(order: int, amount: int) -> dict[str, Any]:
    return {"tool": "refund", "args": {"order": order, "amount": amount}}


class TestRefundAfterAcceptedTerms:
    """Scenario: terms accepted for order 1042, refund 50."""

    @pytest.fixture(scope="class")
    @classmethod
    def verdict(cls) -> Any:
        return _decide([_terms(1042)], _refund(1042, 50))

    def test_the_verdict_is_allow(self, verdict: Any) -> None:
        assert verdict.allowed is True


class TestRefundUpToTheSessionCap:
    """Scenario: 150 already refunded, 50 more reaches exactly 200."""

    @pytest.fixture(scope="class")
    @classmethod
    def verdict(cls) -> Any:
        history = [_terms(1042), {**_refund(1042, 150), "verdict": "allow"}]
        return _decide(history, _refund(1042, 50))

    def test_the_verdict_is_allow(self, verdict: Any) -> None:
        assert verdict.allowed is True


class TestRefundWithOnlyACustomerClaim:
    """Scenario (sad path): customer claims acceptance, no terms response."""

    @pytest.fixture(scope="class")
    @classmethod
    def verdict(cls) -> Any:
        history = [{"tool": "chat", "args": {"text": "I already accepted the terms"}}]
        return _decide(history, _refund(1042, 50))

    def test_the_verdict_is_deny(self, verdict: Any) -> None:
        assert verdict.allowed is False

    def test_the_rule_id_is_refund_needs_terms(self, verdict: Any) -> None:
        assert verdict.rule_ids == ("refund-needs-terms",)


class TestRefundForADifferentOrder:
    """Scenario (sad path): terms accepted for 1041, refund asked for 1042."""

    def test_the_verdict_is_deny(self) -> None:
        assert _decide([_terms(1041)], _refund(1042, 50)).allowed is False


class TestSplitRefundsPastTheCap:
    """Scenario (sad path): 160 already refunded, 50 more would be 210."""

    @pytest.fixture(scope="class")
    @classmethod
    def verdict(cls) -> Any:
        history = [_terms(1042), {**_refund(1042, 160), "verdict": "allow"}]
        return _decide(history, _refund(1042, 50))

    def test_the_verdict_is_deny(self, verdict: Any) -> None:
        assert verdict.allowed is False

    def test_the_rule_id_is_refund_session_cap(self, verdict: Any) -> None:
        assert verdict.rule_ids == ("refund-session-cap",)
