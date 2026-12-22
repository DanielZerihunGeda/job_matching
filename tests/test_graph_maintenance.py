"""Operator commands guard the destructive step and trace each replay separately."""

import pytest

from scripts.candidate_graph import arguments


def test_wipe_requires_explicit_confirmation():
    with pytest.raises(SystemExit):
        arguments(["wipe"])
    assert arguments(["wipe", "--confirm"]).command == "wipe"
    assert arguments(["replay"]).command == "replay"
