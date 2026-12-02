import { appendFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { pathToFileURL } from "node:url";
import { Effect } from "effect";

type JsonObject = Record<string, unknown>;

export interface RiskObservation extends JsonObject {
  readonly base_asset: string;
  readonly observed_at_ms: number;
  readonly bitget_mid: string;
  readonly mexc_mid: string;
  readonly signed_spread_100_ln: string;
  readonly bitget_book_age_ms: number;
  readonly mexc_book_age_ms: number;
  readonly source_timestamp_skew_ms: number;
  readonly quality_pass: boolean;
}

interface Candidate {
  readonly base_asset: string;
  readonly bitget_symbol: string;
  readonly mexc_symbol: string;
}

interface Ticker {
  readonly bid: number;
  readonly ask: number;
  readonly timestamp_ms: number;
  readonly received_at_ms: number;
}

interface ClockOffsets {
  readonly bitget: number;
  readonly mexc: number;
}

interface SampleOutcome {
  readonly asset: string;
  readonly status: "accepted" | "quality_rejected" | "failed";
  readonly observation?: RiskObservation;
  readonly reason?: string;
}

interface Config {
  readonly forecastPath: string;
  readonly baseRiskPath: string;
  readonly samplerRiskPath: string;
  readonly pairObservationsPath: string;
  readonly clockSummaryPath: string;
  readonly summaryPath: string;
  readonly rounds: number;
  readonly intervalSeconds: number;
  readonly targetReturns: number;
}

const MAX_BOOK_AGE_MS = 15_000;
const MAX_SOURCE_SKEW_MS = 10_000;
const MAX_RECEIVE_SKEW_MS = 10_000;
const MIN_PRICE_RATIO = 0.5;
const MAX_PRICE_RATIO = 2;
const SPREAD_RECONCILIATION_TOLERANCE = 0.000001;
const RISK_RETENTION_HOURS = 48;
const CROSS_SECTIONAL_BUCKET_MS = 60_000;
const ROBUST_MAD_MULTIPLIER = 8;
const ROBUST_NORMAL_SCALE = 1.4826;

function argument(name: string, fallback: string): string {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback;
}

function readConfig(): Config {
  const rounds = Number(argument("rounds", "5"));
  const intervalSeconds = Number(argument("interval-seconds", "60"));
  const targetReturns = Number(argument("target-returns", "36"));
  if (![rounds, intervalSeconds, targetReturns].every(Number.isInteger) ||
      rounds < 1 || intervalSeconds < 30 || intervalSeconds > 90 || targetReturns < 30) {
    throw new Error("rounds, interval and target-return settings are outside safe bounds");
  }
  return {
    forecastPath: argument("forecast", "paper-state/walk_forward_forecast.json"),
    baseRiskPath: argument("base-risk", "paper-state/recent_execution_risk_observations.jsonl"),
    samplerRiskPath: argument("sampler-risk", "risk-state/risk_observations.jsonl"),
    pairObservationsPath: argument("pair-observations", "research-state/latest_paired_depth_observations.jsonl"),
    clockSummaryPath: argument("clock-summary", "research-state/latest_depth_capture_summary.json"),
    summaryPath: argument("summary", "risk-state/sampling_summary.json"),
    rounds,
    intervalSeconds,
    targetReturns,
  };
}

function parseJsonLines(content: string): RiskObservation[] {
  const rows: RiskObservation[] = [];
  for (const [index, line] of content.split(/\r?\n/).entries()) {
    if (!line.trim()) continue;
    try {
      const row = JSON.parse(line) as RiskObservation;
      if (row && typeof row === "object") rows.push(row);
    } catch (error) {
      throw new Error(`Invalid JSONL row ${index + 1}: ${String(error)}`);
    }
  }
  return rows;
}

function median(values: readonly number[]): number {
  const ordered = [...values].sort((a, b) => a - b);
  const middle = Math.floor(ordered.length / 2);
  return ordered.length % 2 === 1
    ? ordered[middle]
    : (ordered[middle - 1] + ordered[middle]) / 2;
}

function usableObservation(row: RiskObservation): boolean {
  if (row.quality_pass !== true) return false;
  const asset = String(row.base_asset ?? "").trim().toUpperCase();
  const stamp = Number(row.observed_at_ms);
  const bitgetMid = Number(row.bitget_mid);
  const mexcMid = Number(row.mexc_mid);
  const spread = Number(row.signed_spread_100_ln);
  const bitgetAge = Number(row.bitget_book_age_ms);
  const mexcAge = Number(row.mexc_book_age_ms);
  const skew = Number(row.source_timestamp_skew_ms);
  if (!asset || !Number.isSafeInteger(stamp) || stamp <= 0) return false;
  if (![bitgetMid, mexcMid, spread, bitgetAge, mexcAge, skew].every(Number.isFinite)) {
    return false;
  }
  if (bitgetMid <= 0 || mexcMid <= 0 || bitgetAge < 0 || mexcAge < 0 || skew < 0) {
    return false;
  }
  if (Math.max(bitgetAge, mexcAge) > MAX_BOOK_AGE_MS || skew > MAX_SOURCE_SKEW_MS) {
    return false;
  }
  const ratio = bitgetMid / mexcMid;
  if (ratio < MIN_PRICE_RATIO || ratio > MAX_PRICE_RATIO) return false;
  return Math.abs(100 * Math.log(ratio) - spread) <= SPREAD_RECONCILIATION_TOLERANCE;
}

/** Mirrors the Python research quality screen, including conflict and robust-outlier rejection. */
export function screenRiskObservations(rows: readonly RiskObservation[]): RiskObservation[] {
  const byIdentity = new Map<string, RiskObservation>();
  const conflicting = new Set<string>();
  const signature = (row: RiskObservation): string => [
    row.bitget_mid, row.mexc_mid, row.signed_spread_100_ln,
    row.bitget_book_age_ms, row.mexc_book_age_ms, row.source_timestamp_skew_ms,
  ].map(String).join("|");

  for (const row of rows) {
    if (!usableObservation(row)) continue;
    const asset = String(row.base_asset).trim().toUpperCase();
    const stamp = Number(row.observed_at_ms);
    const key = `${asset}\u0000${stamp}`;
    const normalized = { ...row, base_asset: asset, observed_at_ms: stamp };
    const prior = byIdentity.get(key);
    if (!prior) byIdentity.set(key, normalized);
    else if (signature(prior) !== signature(normalized)) conflicting.add(key);
  }

  for (const key of conflicting) byIdentity.delete(key);
  const candidates = [...byIdentity.values()];
  const byBucket = new Map<number, RiskObservation[]>();
  for (const row of candidates) {
    const bucket = Math.floor(row.observed_at_ms / CROSS_SECTIONAL_BUCKET_MS);
    const bucketRows = byBucket.get(bucket) ?? [];
    bucketRows.push(row);
    byBucket.set(bucket, bucketRows);
  }

  const cutoffs = new Map<number, number>();
  for (const [bucket, bucketRows] of byBucket) {
    if (bucketRows.length < 30) continue;
    const absolute = bucketRows.map((row) => Math.abs(Number(row.signed_spread_100_ln)));
    const center = median(absolute);
    const mad = median(absolute.map((value) => Math.abs(value - center)));
    cutoffs.set(
      bucket,
      Math.max(center + ROBUST_MAD_MULTIPLIER * ROBUST_NORMAL_SCALE * mad, center * 5),
    );
  }

  return candidates.filter((row) => {
    const cutoff = cutoffs.get(Math.floor(row.observed_at_ms / CROSS_SECTIONAL_BUCKET_MS));
    return cutoff === undefined || Math.abs(Number(row.signed_spread_100_ln)) <= cutoff;
  });
}

/** Counts only adjacent, quality-passed 30–90 second returns used by the paper risk gate. */
export function countValidReturnIntervals(
  rows: readonly RiskObservation[],
  asset: string,
): number {
  const normalizedAsset = asset.trim().toUpperCase();
  const selected = screenRiskObservations(rows)
    .filter((row) => row.base_asset === normalizedAsset)
    .sort((left, right) => left.observed_at_ms - right.observed_at_ms);
  let count = 0;
  for (let index = 1; index < selected.length; index += 1) {
    const elapsed = selected[index].observed_at_ms - selected[index - 1].observed_at_ms;
    if (elapsed >= 30_000 && elapsed <= 90_000) count += 1;
  }
  return count;
}

function positive(value: unknown, label: string): number {
  const result = Number(value);
  if (!Number.isFinite(result) || result <= 0) {
    throw new Error(`${label} is not a finite positive number`);
  }
  return result;
}

function parseBitgetTicker(payload: unknown, symbol: string): Omit<Ticker, "received_at_ms"> {
  const root = payload as { code?: string; msg?: string; data?: unknown };
  if (root.code !== "00000") {
    throw new Error(`Bitget returned code ${String(root.code)}: ${String(root.msg ?? "")}`);
  }
  const entries = Array.isArray(root.data) ? root.data : [];
  const row = entries[0] as Record<string, unknown> | undefined;
  if (!row || row.symbol !== symbol) throw new Error(`Bitget ticker missing/mismatched for ${symbol}`);
  return {
    bid: positive(row.bidPr, `Bitget ${symbol} bid`),
    ask: positive(row.askPr, `Bitget ${symbol} ask`),
    timestamp_ms: positive(row.ts, `Bitget ${symbol} timestamp`),
  };
}

function parseMexcTicker(payload: unknown, symbol: string): Omit<Ticker, "received_at_ms"> {
  const root = payload as { success?: boolean; code?: number; data?: unknown };
  if (root.success !== true || root.code !== 0) {
    throw new Error(`MEXC ticker returned code ${String(root.code)} for ${symbol}`);
  }
  const row = root.data as Record<string, unknown> | undefined;
  if (!row || row.symbol !== symbol) throw new Error(`MEXC ticker missing/mismatched for ${symbol}`);
  return {
    bid: positive(row.bid1, `MEXC ${symbol} bid`),
    ask: positive(row.ask1, `MEXC ${symbol} ask`),
    timestamp_ms: positive(row.timestamp, `MEXC ${symbol} timestamp`),
  };
}

function getJson(url: string, label: string): Effect.Effect<unknown, Error> {
  return Effect.tryPromise({
    try: async () => {
      const response = await fetch(url, {
        headers: { accept: "application/json" },
        signal: AbortSignal.timeout(8_000),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status} ${response.statusText}`);
      return await response.json() as unknown;
    },
    catch: (cause) => new Error(`${label}: ${cause instanceof Error ? cause.message : String(cause)}`),
  });
}

function fetchBitgetTicker(symbol: string): Effect.Effect<Ticker, Error> {
  const params = new URLSearchParams({ productType: "USDT-FUTURES", symbol });
  const url = `https://api.bitget.com/api/v2/mix/market/ticker?${params.toString()}`;
  return Effect.map(getJson(url, `Bitget ${symbol}`), (payload) => ({
    ...parseBitgetTicker(payload, symbol),
    received_at_ms: Date.now(),
  }));
}

function fetchMexcTicker(symbol: string): Effect.Effect<Ticker, Error> {
  const params = new URLSearchParams({ symbol });
  const url = `https://contract.mexc.com/api/v1/contract/ticker?${params.toString()}`;
  return Effect.map(getJson(url, `MEXC ${symbol}`), (payload) => ({
    ...parseMexcTicker(payload, symbol),
    received_at_ms: Date.now(),
  }));
}

export function buildRiskObservation(
  asset: string,
  bitget: Ticker,
  mexc: Ticker,
  offsets: ClockOffsets,
  observedAtMs: number,
): RiskObservation {
  const bitgetEvent = bitget.timestamp_ms + offsets.bitget;
  const mexcEvent = mexc.timestamp_ms + offsets.mexc;
  const bitgetAge = observedAtMs - bitgetEvent;
  const mexcAge = observedAtMs - mexcEvent;
  const sourceSkew = Math.abs(bitgetEvent - mexcEvent);
  const receiveSkew = Math.abs(bitget.received_at_ms - mexc.received_at_ms);
  const bitgetMid = (bitget.bid + bitget.ask) / 2;
  const mexcMid = (mexc.bid + mexc.ask) / 2;
  if (bitget.bid > bitget.ask || mexc.bid > mexc.ask) {
    throw new Error(`${asset} received a crossed top-of-book quote`);
  }
  const ratio = bitgetMid / mexcMid;
  const spread = 100 * Math.log(ratio);
  const reasons: string[] = [];
  if (bitgetAge < 0 || bitgetAge > MAX_BOOK_AGE_MS) reasons.push("bitget_quote_age_outside_15s");
  if (mexcAge < 0 || mexcAge > MAX_BOOK_AGE_MS) reasons.push("mexc_quote_age_outside_15s");
  if (sourceSkew > MAX_SOURCE_SKEW_MS) reasons.push("source_timestamp_skew_above_10s");
  if (receiveSkew > MAX_RECEIVE_SKEW_MS) reasons.push("receive_timestamp_skew_above_10s");
  if (ratio < MIN_PRICE_RATIO || ratio > MAX_PRICE_RATIO) reasons.push("price_scale_anomaly");

  return {
    source_type: "candidate_scoped_public_ticker_risk_observation",
    base_asset: asset.trim().toUpperCase(),
    observed_at_ms: observedAtMs,
    bitget_mid: String(bitgetMid),
    mexc_mid: String(mexcMid),
    signed_spread_100_ln: String(spread),
    bitget_book_age_ms: bitgetAge,
    mexc_book_age_ms: mexcAge,
    source_timestamp_skew_ms: sourceSkew,
    bitget_receive_timestamp_ms: bitget.received_at_ms,
    mexc_receive_timestamp_ms: mexc.received_at_ms,
    receive_timestamp_skew_ms: receiveSkew,
    quality_pass: reasons.length === 0,
    quality_reasons: reasons,
  };
}

function sampleAsset(
  candidate: Candidate,
  offsets: ClockOffsets,
): Effect.Effect<SampleOutcome> {
  const attempt = Effect.gen(function* () {
    const [bitget, mexc] = yield* Effect.all(
      [fetchBitgetTicker(candidate.bitget_symbol), fetchMexcTicker(candidate.mexc_symbol)],
      { concurrency: 2 },
    );
    const observation = buildRiskObservation(
      candidate.base_asset,
      bitget,
      mexc,
      offsets,
      Date.now(),
    );
    if (!observation.quality_pass) {
      return {
        asset: candidate.base_asset,
        status: "quality_rejected" as const,
        reason: (observation.quality_reasons as string[]).join(","),
      };
    }
    return {
      asset: candidate.base_asset,
      status: "accepted" as const,
      observation,
    };
  });

  return attempt.pipe(
    Effect.catch((error) => Effect.succeed({
      asset: candidate.base_asset,
      status: "failed" as const,
      reason: error instanceof Error ? error.message : String(error),
    })),
  );
}

async function readTextOrEmpty(path: string): Promise<string> {
  try {
    return await readFile(path, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return "";
    throw error;
  }
}

async function loadInputs(config: Config): Promise<{
  forecast: JsonObject;
  candidates: Candidate[];
  offsets: ClockOffsets;
  baseRows: RiskObservation[];
  samplerRows: RiskObservation[];
}> {
  const [forecastText, pairText, clockText, baseRiskText, samplerRiskText] = await Promise.all([
    readTextOrEmpty(config.forecastPath),
    readTextOrEmpty(config.pairObservationsPath),
    readTextOrEmpty(config.clockSummaryPath),
    readTextOrEmpty(config.baseRiskPath),
    readTextOrEmpty(config.samplerRiskPath),
  ]);
  if (!forecastText) throw new Error(`Validated forecast not found: ${config.forecastPath}`);
  const forecast = JSON.parse(forecastText) as JsonObject;
  if (forecast.holdout_validated !== true || forecast.status !== "validated_walk_forward_forecast") {
    throw new Error("Current paper forecast is not independently holdout-validated");
  }
  const forecasts = forecast.candidate_forecasts as Record<string, unknown> | undefined;
  if (!forecasts || typeof forecasts !== "object") {
    throw new Error("Validated forecast candidate map is missing");
  }

  const pairByAsset = new Map<string, Candidate>();
  for (const row of parseJsonLines(pairText)) {
    const asset = String(row.base_asset ?? "").trim().toUpperCase();
    const bitgetSymbol = String(row["bitget_symbol"] ?? "");
    const mexcSymbol = String(row["mexc_symbol"] ?? "");
    if (asset && bitgetSymbol && mexcSymbol) {
      pairByAsset.set(asset, {
        base_asset: asset,
        bitget_symbol: bitgetSymbol,
        mexc_symbol: mexcSymbol,
      });
    }
  }
  const candidates = Object.keys(forecasts)
    .map((asset) => pairByAsset.get(asset.trim().toUpperCase()))
    .filter((candidate): candidate is Candidate => candidate !== undefined)
    .sort((left, right) => left.base_asset.localeCompare(right.base_asset));
  if (Object.keys(forecasts).length > 0 && candidates.length === 0) {
    throw new Error("No forecast candidates could be mapped to the latest shared USDT-perpetual universe");
  }

  if (!clockText) throw new Error(`Clock calibration summary missing: ${config.clockSummaryPath}`);
  const clockSummary = JSON.parse(clockText) as JsonObject;
  const calibrations = clockSummary.clock_calibrations as Record<string, JsonObject> | undefined;
  const bitgetOffset = Number(calibrations?.bitget?.offset_ms);
  const mexcOffset = Number(calibrations?.mexc?.offset_ms);
  if (!Number.isFinite(bitgetOffset) || !Number.isFinite(mexcOffset)) {
    throw new Error("Current Bitget and MEXC clock offsets are missing or invalid");
  }

  return {
    forecast,
    candidates,
    offsets: { bitget: bitgetOffset, mexc: mexcOffset },
    baseRows: parseJsonLines(baseRiskText),
    samplerRows: parseJsonLines(samplerRiskText),
  };
}

async function run(): Promise<void> {
  const config = readConfig();
  const loaded = await loadInputs(config);
  const nowMs = Date.now();
  const cutoffMs = nowMs - RISK_RETENTION_HOURS * 60 * 60 * 1000;
  let samplerRows = loaded.samplerRows.filter(
    (row) => Number(row.observed_at_ms) >= cutoffMs && Number(row.observed_at_ms) <= nowMs,
  );
  const allRows = (): RiskObservation[] => [...loaded.baseRows, ...samplerRows];
  const initialCounts = Object.fromEntries(
    loaded.candidates.map((candidate) => [
      candidate.base_asset,
      countValidReturnIntervals(allRows(), candidate.base_asset),
    ]),
  );

  const diagnostics: SampleOutcome[] = [];
  let roundsCompleted = 0;
  for (let round = 0; round < config.rounds; round += 1) {
    const pending = loaded.candidates.filter(
      (candidate) =>
        countValidReturnIntervals(allRows(), candidate.base_asset) < config.targetReturns,
    );
    if (pending.length === 0) break;
    if (round > 0) {
      await Effect.runPromise(Effect.sleep(`${config.intervalSeconds} seconds`));
    }
    const outcomes = await Effect.runPromise(
      Effect.all(
        pending.map((candidate) => sampleAsset(candidate, loaded.offsets)),
        { concurrency: 3 },
      ),
    );
    roundsCompleted += 1;
    for (const outcome of outcomes) {
      diagnostics.push(outcome);
      if (outcome.status === "accepted" && outcome.observation) {
        samplerRows.push(outcome.observation);
      }
    }
  }

  samplerRows = samplerRows
    .filter((row) => Number(row.observed_at_ms) >= cutoffMs && Number(row.observed_at_ms) <= Date.now());
  const combined = allRows();
  const finalCounts = Object.fromEntries(
    loaded.candidates.map((candidate) => [
      candidate.base_asset,
      countValidReturnIntervals(combined, candidate.base_asset),
    ]),
  );
  const pendingAssets = loaded.candidates
    .filter((candidate) => (finalCounts[candidate.base_asset] ?? 0) < config.targetReturns)
    .map((candidate) => candidate.base_asset);

  const summary = {
    generated_at_utc: new Date().toISOString(),
    mode: "public_read_only_effect_ts_candidate_risk_sampling",
    candidate_count: loaded.candidates.length,
    target_valid_one_minute_returns_per_candidate: config.targetReturns,
    rounds_requested: config.rounds,
    rounds_completed: roundsCompleted,
    interval_seconds: config.intervalSeconds,
    new_quality_pass_rows: diagnostics.filter((item) => item.status === "accepted").length,
    quality_rejected_samples: diagnostics.filter((item) => item.status === "quality_rejected").length,
    failed_samples: diagnostics.filter((item) => item.status === "failed").length,
    initial_valid_return_counts: initialCounts,
    final_valid_return_counts: finalCounts,
    pending_assets: pendingAssets,
    diagnostics,
    paper_trading: false,
  };

  if (diagnostics.some((item) => item.status === "accepted")) {
    await mkdir(dirname(config.samplerRiskPath), { recursive: true });
    const retained = screenRiskObservations(samplerRows);
    await writeFile(
      config.samplerRiskPath,
      retained.map((row) => JSON.stringify(row)).join("\n") + (retained.length ? "\n" : ""),
      "utf8",
    );
    await mkdir(dirname(config.summaryPath), { recursive: true });
    await writeFile(config.summaryPath, JSON.stringify(summary, null, 2) + "\n", "utf8");
  }
  process.stdout.write(JSON.stringify(summary, null, 2) + "\n");
}

// Keep module imports side-effect-free so the exported validation helpers can be
// exercised by Node's test runner without launching a live sampling cycle.
const isDirectExecution =
  process.argv[1] !== undefined &&
  import.meta.url === pathToFileURL(process.argv[1]).href;

if (isDirectExecution) {
  const program = Effect.tryPromise({
    try: run,
    catch: (cause) => new Error(cause instanceof Error ? cause.message : String(cause)),
  });
  Effect.runPromise(program).catch((error: unknown) => {
    process.stderr.write(`EXECUTION_RISK_SAMPLER_FAILED: ${error instanceof Error ? error.message : String(error)}\\n`);
    process.exitCode = 1;
  });
}
