from types import SimpleNamespace
import json

from exchange_convergence import funding_capture


class _FakeClient:
    def __init__(self, venue):
        self.venue = venue

    def get_json(self, path, params=None):
        if self.venue == "bitget":
            if "history-fund-rate" in path:
                return {
                    "code": "00000",
                    "data": [{
                        "fundingRate": "0.0001",
                        "fundingRateTimestamp": "1700000000000",
                        "fundingRateInterval": "4",
                    }],
                }
            return {
                "code": "00000",
                "data": [{
                    "fundingRate": "0.0001",
                    "nextUpdate": "1700003600000",
                    "fundingRateInterval": "4",
                }],
            }
        if path.endswith("/history"):
            return {
                "success": True,
                "code": 0,
                "data": [{
                    "fundingRate": "0.00005",
                    "settleTime": "1700000000000",
                    "collectCycle": "4",
                }],
            }
        return {
            "success": True,
            "data": {
                "fundingRate": "0.00005",
                "nextSettleTime": "1700003600000",
                "collectCycle": "4",
            },
        }


class _FakeAdapter:
    def __init__(self, venue):
        self.client = _FakeClient(venue)

    def contracts(self):
        return []


def test_full_universe_funding_capture_uses_bounded_workers_and_persists_all_records(tmp_path, monkeypatch):
    pairs = [
        SimpleNamespace(
            base_asset=asset,
            bitget=SimpleNamespace(symbol=f"{asset}USDT"),
            mexc=SimpleNamespace(symbol=f"{asset}_USDT"),
        )
        for asset in ("BTC", "ETH")
    ]
    monkeypatch.setattr(funding_capture, "BitgetPublicAdapter", lambda: _FakeAdapter("bitget"))
    monkeypatch.setattr(funding_capture, "MexcPublicAdapter", lambda: _FakeAdapter("mexc"))
    monkeypatch.setattr(
        funding_capture,
        "build_common_universe",
        lambda bitget, mexc: SimpleNamespace(common=pairs),
    )

    output = tmp_path / "capture"
    state = tmp_path / "state"
    summary = funding_capture.capture(output, state_dir=state, limit=10, workers=2)

    assert summary["worker_count"] == 2
    assert summary["common_universe_count"] == 2
    assert summary["counts"]["pairs_completed"] == 2
    assert summary["counts"]["bitget_historical_records"] == 2
    assert summary["counts"]["mexc_historical_records"] == 2
    assert summary["counts"]["bitget_current_records"] == 2
    assert summary["counts"]["mexc_current_records"] == 2
    assert summary["errors_count"] == 0
    assert summary["complete_for_all_pairs"] is True
    assert summary["status"] == "complete"
    captured = [
        json.loads(line)
        for line in (output / "funding_observations.jsonl").read_text().splitlines()
    ]
    persisted = (state / "funding_observations.jsonl").read_text().splitlines()
    assert len(captured) == 8
    assert len(persisted) == 8
    assert all(row["record_type"] == "current_estimate" for row in captured if row.get("record_type"))
