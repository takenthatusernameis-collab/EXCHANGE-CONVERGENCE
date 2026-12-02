import test from "node:test";
import assert from "node:assert/strict";
import {
  buildRiskObservation,
  countValidReturnIntervals,
  screenRiskObservations,
  type RiskObservation,
} from "./execution-risk-sampler.js";

function row(asset: string, stamp: number, spread = 0.1): RiskObservation {
  return {
    base_asset: asset,
    observed_at_ms: stamp,
    bitget_mid: String(Math.exp(spread / 100)),
    mexc_mid: "1",
    signed_spread_100_ln: String(spread),
    bitget_book_age_ms: 1000,
    mexc_book_age_ms: 1200,
    source_timestamp_skew_ms: 500,
    quality_pass: true,
  };
}

test("30 adjacent one-minute returns satisfy the sample threshold", () => {
  const start = 1_800_000_000_000;
  const observations = Array.from({ length: 31 }, (_, index) =>
    row("EVAA", start + index * 60_000, 0.1 + index / 1000),
  );
  assert.equal(countValidReturnIntervals(observations, "EVAA"), 30);
});

test("gaps longer than 90 seconds do not count as one-minute returns", () => {
  const start = 1_800_000_000_000;
  const observations = [
    row("EVAA", start),
    row("EVAA", start + 60_000),
    row("EVAA", start + 180_000),
    row("EVAA", start + 240_000),
  ];
  assert.equal(countValidReturnIntervals(observations, "EVAA"), 2);
});

test("quality-failed and stale observations are excluded", () => {
  const start = 1_800_000_000_000;
  const invalid = {
    ...row("EVAA", start + 60_000),
    quality_pass: false,
  };
  const observations = [
    row("EVAA", start),
    invalid,
    row("EVAA", start + 120_000),
    { ...row("EVAA", start + 180_000), mexc_book_age_ms: 20_000 },
    row("EVAA", start + 240_000),
  ];
  assert.equal(countValidReturnIntervals(observations, "EVAA"), 0);
});

test("conflicting duplicate asset timestamps are rejected", () => {
  const start = 1_800_000_000_000;
  const original = row("EVAA", start, 0.1);
  const conflicting = row("EVAA", start, 0.2);
  assert.equal(screenRiskObservations([original, conflicting]).length, 0);
});

test("cross-sectional outliers are excluded from risk history", () => {
  const start = 1_800_000_000_000;
  const background = Array.from({ length: 30 }, (_, index) =>
    row(`ASSET${index}`, start, 0.1 + index / 10_000),
  );
  const outlier = row("EVAA", start, 10);
  assert.equal(screenRiskObservations([...background, outlier]).some((item) => item.base_asset === "EVAA"), false);
});

test("public ticker observations fail closed on excessive venue skew", () => {
  const now = 1_800_000_000_000;
  const ticker = {
    bid: 100,
    ask: 100.02,
    timestamp_ms: now - 1000,
    received_at_ms: now - 500,
  };
  const observation = buildRiskObservation(
    "EVAA",
    ticker,
    { ...ticker, timestamp_ms: now - 15_000 },
    { bitget: 0, mexc: 0 },
    now,
  );
  assert.equal(observation.quality_pass, false);
  assert.ok((observation.quality_reasons as string[]).includes("source_timestamp_skew_above_10s"));
});
