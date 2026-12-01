import csv
from pathlib import Path

from exchange_convergence.historical_basis_capture import capture_daily_basis


class _FakeBitgetClient:
    def get_json(self, path, params):
        assert path.endswith("history-candles")
        assert params["granularity"] == "1Dutc"
        start, end = int(params["startTime"]), int(params["endTime"])
        rows = []
        stamp = start - (start % 86_400_000)
        while stamp < end:
            rows.append([str(stamp), "100", "101", "99", "100", "1", "100"])
            stamp += 86_400_000
        return {"code": "00000", "data": rows}


class _FakeMexcClient:
    def get_json(self, path, params):
        start, end = int(params["start"]) * 1000, int(params["end"]) * 1000
        times, closes, volumes = [], [], []
        stamp = start - (start % 86_400_000)
        while stamp < end:
            times.append(stamp // 1000)
            closes.append(99)
            volumes.append(1)
            stamp += 86_400_000
        return {"success": True, "code": 0, "data": {"time": times, "close": closes, "vol": volumes}}


class _FakeAdapter:
    def __init__(self, client):
        self.client = client


def test_daily_basis_capture_pairs_only_completed_matching_utc_bars(tmp_path: Path):
    universe = tmp_path / "common.csv"
    with universe.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    now = 1_700_000_000_000
    summary = capture_daily_basis(
        universe_csv=universe,
        state_dir=tmp_path / "state",
        lookback_days=120,
        now_ms=now,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(_FakeMexcClient()),
    )
    assert summary["matched_completed_daily_bars_added"] > 0
    rows = (tmp_path / "state" / "daily_basis_observations.jsonl").read_text().splitlines()
    assert rows
    assert all('"quality_pass":true' in row for row in rows)



def test_daily_basis_capture_rejects_price_scale_mismatch(tmp_path: Path):
    universe = tmp_path / "common.csv"
    with universe.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
        writer.writerow({"base_asset": "ETH", "bitget_symbol": "ETHUSDT", "mexc_symbol": "ETH_USDT"})

    class ScaleMexcClient(_FakeMexcClient):
        def get_json(self, path, params):
            result = super().get_json(path, params)
            if path.endswith("ETH_USDT"):
                result["data"]["close"] = [1000 for _ in result["data"]["close"]]
            return result

    summary = capture_daily_basis(
        universe_csv=universe,
        state_dir=tmp_path / "state",
        lookback_days=120,
        now_ms=1_700_000_000_000,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(ScaleMexcClient()),
    )
    rows = (tmp_path / "state" / "daily_basis_observations.jsonl").read_text().splitlines()
    assert rows
    assert all('"base_asset":"BTC"' in row for row in rows)
    assert summary["rejected_price_scale_pairs"] > 0



def test_daily_basis_capture_is_idempotent_for_same_completed_utc_day(tmp_path: Path):
    universe = tmp_path / "common.csv"
    with universe.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    now = 1_700_000_000_000
    state = tmp_path / "state"
    first = capture_daily_basis(
        universe_csv=universe, state_dir=state, lookback_days=120, now_ms=now,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(_FakeMexcClient()),
    )
    second = capture_daily_basis(
        universe_csv=universe, state_dir=state, lookback_days=120, now_ms=now,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(_FakeMexcClient()),
    )
    assert first["total_daily_observations"] == second["total_daily_observations"]
    assert second["pairs_fetched"] == 0


def test_increasing_lookback_reopens_full_backfill_for_existing_assets(tmp_path: Path):
    universe = tmp_path / "common.csv"
    with universe.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    now = 1_700_000_000_000
    state = tmp_path / "state"
    first = capture_daily_basis(
        universe_csv=universe, state_dir=state, lookback_days=120, now_ms=now,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(_FakeMexcClient()),
    )
    second = capture_daily_basis(
        universe_csv=universe, state_dir=state, lookback_days=180, now_ms=now,
        bitget_adapter=_FakeAdapter(_FakeBitgetClient()),
        mexc_adapter=_FakeAdapter(_FakeMexcClient()),
    )
    assert second["pairs_fetched"] == 1
    assert second["total_daily_observations"] > first["total_daily_observations"]
