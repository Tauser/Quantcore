// Synthetic values only. Run with `npm test` (Node strips the types).
import assert from "node:assert/strict";
import { test } from "node:test";

import { distanceToSegment, logicalOf, timeOf } from "./drawings.ts";
import { crossed, decimalsOf, heikinAshi, mergeBars, parseEvents, reloadSeries, toBar } from "./market.ts";

const bar = (time: number, close: number) => ({
  time,
  open: 10,
  high: 14,
  low: 8,
  close,
  volume: 1,
});

test("merge keeps one bar per opening, the newer reading winning, in order", () => {
  const merged = mergeBars([bar(60, 1), bar(120, 2)], [bar(0, 3), bar(120, 4)]);
  assert.deepEqual(
    merged.map((b) => [b.time, b.close]),
    [
      [0, 3],
      [60, 1],
      [120, 4],
    ],
  );
});

test("heikin ashi follows its recurrence", () => {
  const [first, second] = heikinAshi([bar(0, 12), bar(60, 12)]);
  assert.equal(first.open, 11);
  assert.equal(first.close, 11);
  assert.equal(second.open, 11);
});

test("wire candles become numbers at their UTC second", () => {
  const wire = { open_at: "1970-01-01T00:01:00+00:00", open: "1.5", high: "2", low: "1" };
  assert.equal(toBar({ ...wire, close: "1.75", volume: "3" }).time, 60);
});

test("price decimals ignore trailing zeros", () => {
  assert.equal(decimalsOf("0.01230000"), 4);
  assert.equal(decimalsOf("67000.00000000"), 2);
  assert.equal(decimalsOf("3.1E-7"), 8);
  assert.equal(decimalsOf("1.5E+3"), 2);
});

test("events are parsed only when complete and heartbeats are ignored", () => {
  const parsed = parseEvents(': heartbeat\n\nevent: candle\ndata: {"a":1}\n\nevent: sta');
  assert.deepEqual(parsed.events, [{ event: "candle", data: '{"a":1}' }]);
  assert.equal(parsed.rest, "event: sta");
});

test("drawing points keep their time between bars and outside the data", () => {
  const times = [0, 60, 120];
  assert.equal(logicalOf(times, 90), 1.5);
  assert.equal(logicalOf(times, 240), 4);
  assert.equal(timeOf(times, 1.5), 90);
  assert.equal(timeOf(times, -1), -60);
  assert.equal(distanceToSegment(5, 3, 0, 0, 10, 0), 3);
  assert.equal(distanceToSegment(13, 4, 0, 0, 10, 0), 5);
});

test("a price alert fires on reaching its level from its own side", () => {
  assert.equal(crossed({ symbol: "A-B", above: true, price: 10 }, 10), true);
  assert.equal(crossed({ symbol: "A-B", above: true, price: 10 }, 9.9), false);
  assert.equal(crossed({ symbol: "A-B", above: false, price: 10 }, 9.9), true);
});

test("a gap never moves the replay in time", () => {
  const shown = [bar(0, 10), bar(60, 20), bar(120, 30)];
  const far = [bar(600, 110), bar(660, 120)];
  const held = reloadSeries(shown, far, true);
  assert.deepEqual(held.bars, shown);
  assert.equal(held.stale, true);
  assert.deepEqual(reloadSeries(shown, far, false).bars, far);
  const overlap = reloadSeries(shown.slice(1), [bar(0, 99), bar(120, 31), bar(180, 40)], true);
  assert.deepEqual(
    overlap.bars.map((b) => [b.time, b.close]),
    [
      [60, 20],
      [120, 31],
      [180, 40],
    ],
  );
});
