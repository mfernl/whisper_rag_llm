def test_ci_gate_throwaway():
    """Spec 004 T12 (AC-1.4, AC-2.1): fails on purpose to check that red CI blocks the merge. Never merged."""
    assert False, "throwaway failing test for spec 004 T12"
