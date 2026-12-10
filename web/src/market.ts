// Pure helpers of the chart: no network and no DOM, so Node can test them directly.

export type Bar = {
  time: number; // UTC seconds of the opening
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

export type WireCandle = {
  open_at: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
};

export const toBar = (c: WireCandle): Bar => ({
  time: Date.parse(c.open_at) / 1000,
  open: Number(c.open),
  high: Number(c.high),
  low: Number(c.low),
  close: Number(c.close),
  volume: Number(c.volume),
});

/** Union by opening time, the newer reading winning, in ascending order. */
export function mergeBars(current: readonly Bar[], incoming: readonly Bar[]): Bar[] {
  const byTime = new Map(current.map((b) => [b.time, b]));
  for (const bar of incoming) byTime.set(bar.time, bar);
  return [...byTime.values()].sort((a, b) => a.time - b.time);
}

/**
 * The series after reading the latest page again. A page that does not reach the series on
 * screen replaces it, except during replay: there the series stays as it is (the cursor is a
 * position in it) and `stale` asks for the replacement when the replay ends.
 */
export function reloadSeries(
  current: readonly Bar[],
  page: readonly Bar[],
  replaying: boolean,
): { bars: Bar[]; stale: boolean } {
  if (!current.length) return { bars: [...page], stale: false };
  const reaches = page.length > 0 && page[0].time <= current[current.length - 1].time;
  if (!replaying) return { bars: reaches ? mergeBars(current, page) : [...page], stale: false };
  if (!reaches) return { bars: [...current], stale: page.length > 0 };
  // Nothing may be inserted before the first bar: it would shift the cursor.
  return {
    bars: mergeBars(
      current,
      page.filter((b) => b.time >= current[0].time),
    ),
    stale: false,
  };
}

export function heikinAshi(bars: readonly Bar[]): Bar[] {
  const out: Bar[] = [];
  for (const bar of bars) {
    const previous = out[out.length - 1];
    const close = (bar.open + bar.high + bar.low + bar.close) / 4;
    const open = previous ? (previous.open + previous.close) / 2 : (bar.open + bar.close) / 2;
    out.push({
      time: bar.time,
      open,
      close,
      high: Math.max(bar.high, open, close),
      low: Math.min(bar.low, open, close),
      volume: bar.volume,
    });
  }
  return out;
}

/** Decimal places that matter in a price sent as text ("0.01230000" has 4). */
export function decimalsOf(price: string): number {
  // Very small prices arrive in exponent form ("3.1E-7" is eight places).
  const [mantissa, exponent = "0"] = price.toLowerCase().split("e");
  const fraction = mantissa.split(".")[1]?.replace(/0+$/, "") ?? "";
  return Math.min(Math.max(fraction.length - Number(exponent), 2), 8);
}

/** Splits a server-sent event buffer into complete events and the unfinished rest. */
export function parseEvents(buffer: string): {
  events: { event: string; data: string }[];
  rest: string;
} {
  const blocks = buffer.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events = [];
  for (const block of blocks) {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event: ")) event = line.slice(7);
      else if (line.startsWith("data: ")) data.push(line.slice(6));
    }
    if (data.length) events.push({ event, data: data.join("\n") });
  }
  return { events, rest };
}

export type PriceAlert = {
  symbol: string;
  above: boolean;
  price: number;
  firedAt?: string;
};

export const crossed = (alert: PriceAlert, last: number): boolean =>
  alert.above ? last >= alert.price : last <= alert.price;
