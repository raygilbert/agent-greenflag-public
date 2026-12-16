"""STORY-031: trace timestamps as whole epoch seconds, for time windows."""

from __future__ import annotations

import pytest

from agent_greenflag.timestamps import MAX_EPOCH_SECONDS, epoch_seconds, format_utc


class TestEpochSeconds:
    def test_reads_a_utc_time_with_z(self) -> None:
        assert epoch_seconds("1970-01-01T00:01:00Z") == 60

    def test_reads_an_offset(self) -> None:
        assert epoch_seconds("1970-01-01T01:00:00+01:00") == 0

    def test_floors_a_fraction_of_a_second(self) -> None:
        assert epoch_seconds("2026-12-04T10:00:00.999999+00:00") == epoch_seconds(
            "2026-12-04T10:00:00Z"
        )

    @pytest.mark.parametrize(
        "ts", ["", "   ", "not a time", "2026-12-04T10:00:00", "2026-13-04T10:00:00Z"]
    )
    def test_refuses_what_it_cannot_place(self, ts: str) -> None:
        assert epoch_seconds(ts) is None

    def test_refuses_a_time_before_the_epoch(self) -> None:
        assert epoch_seconds("1969-12-31T23:59:59Z") is None


class TestFormatUtc:
    def test_round_trips(self) -> None:
        assert format_utc(epoch_seconds("2026-12-04T10:20:30Z") or 0) == "2026-12-04T10:20:30Z"

    def test_the_last_supported_second(self) -> None:
        assert format_utc(MAX_EPOCH_SECONDS) == "9999-12-31T23:59:59Z"

    @pytest.mark.parametrize("seconds", [-1, MAX_EPOCH_SECONDS + 1])
    def test_refuses_out_of_range(self, seconds: int) -> None:
        with pytest.raises(ValueError, match="outside the supported range"):
            format_utc(seconds)
