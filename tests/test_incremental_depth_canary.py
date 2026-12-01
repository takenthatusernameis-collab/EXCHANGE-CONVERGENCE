from exchange_convergence.incremental_depth_canary import synthetic_gap_recovery_self_test


def test_synthetic_gap_recovery_self_test_applies_missing_versions_and_resumes_live_updates():
    result = synthetic_gap_recovery_self_test()
    assert result["passed"] is True
    assert result["starting_version"] == 100
    assert result["missing_versions"] == [101, 102]
    assert result["recovered_versions"] == [101, 102]
    assert result["final_version"] == 103
