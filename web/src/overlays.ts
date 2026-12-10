// Extra series on top of a chart: the QuantCore indicators and the compared assets.
import {
  HistogramSeries,
  type IChartApi,
  type ISeriesApi,
  LineSeries,
  type SeriesType,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";

import { get } from "./api.ts";
import { toBar, type WireCandle } from "./market.ts";

export type Indicator = { name: string; params: Record<string, string>; overlay: boolean };

export type Context = { chart: IChartApi; dead: boolean };

type Line = { series: ISeriesApi<SeriesType>; data: { time: UTCTimestamp; value: number }[] };

export const COLORS = ["#f7a600", "#2962ff", "#ab47bc", "#26a69a", "#ec407a", "#8d6e63"];

// The chart counts bars over every series, and the drawings count over the candles: an
// overlay must never reach back before the first candle, or the drawings would jump.
const visible = (data: Line["data"], since: number, until: number | null) =>
  data.filter((p) => p.time >= since && (until === null || p.time <= until));

const query = (params: Record<string, string>) =>
  Object.entries(params)
    .map(([key, value]) => `p=${encodeURIComponent(`${key}:${value}`)}`)
    .join("&");

/**
 * Draws the chosen indicators; recomputed when a candle closes, clipped during replay.
 * Values come from the API and are never computed in the browser.
 */
export function useIndicators(
  context: Context | null,
  symbol: string,
  interval: string,
  indicators: Indicator[],
  closedAt: number,
  since: number,
  until: number | null,
  onError: (message: string) => void,
): void {
  const lines = useRef(new Map<string, Line>());
  const busy = useRef(false);
  const cut = useRef({ since, until });
  cut.current = { since, until };
  const load = useRef<() => void>(() => {});
  const key = JSON.stringify(indicators);

  useEffect(() => {
    if (!context) return;
    const abort = new AbortController();
    const mine = new Map<string, Line>();
    lines.current = mine;
    busy.current = false;
    load.current = async () => {
      if (busy.current) return;
      busy.current = true;
      let pane = 1;
      // One at a time: it keeps the pane order and spares the source's request budget.
      for (const [index, indicator] of indicators.entries()) {
        const own = indicator.overlay ? 0 : pane++;
        try {
          const body = await get<{
            items: { open_at: string; values: Record<string, string> }[];
          }>(
            `/market/indicators/${symbol}/${interval}/${indicator.name}?${query(indicator.params)}`,
            abort.signal,
          );
          if (context.dead || abort.signal.aborted) return;
          const components = Object.keys(body.items[body.items.length - 1]?.values ?? {});
          components.forEach((component, offset) => {
            const id = `${index}.${component}`;
            let line = mine.get(id);
            if (!line) {
              const options = {
                color: COLORS[(index + offset) % COLORS.length],
                lineWidth: 1 as const,
                priceLineVisible: false,
                lastValueVisible: !indicator.overlay,
                title: components.length > 1 ? component : indicator.name,
              };
              const series = context.chart.addSeries(
                component === "histogram" ? HistogramSeries : LineSeries,
                options,
                own,
              );
              line = { series, data: [] };
              mine.set(id, line);
            }
            line.data = body.items
              .filter((p) => component in p.values)
              .map((p) => ({
                time: (Date.parse(p.open_at) / 1000) as UTCTimestamp,
                value: Number(p.values[component]),
              }));
            line.series.setData(visible(line.data, cut.current.since, cut.current.until));
          });
          onError("");
        } catch (error) {
          if (!abort.signal.aborted) onError(`${indicator.name}: ${(error as Error).message}`);
        }
      }
      busy.current = false;
    };
    load.current();
    return () => {
      abort.abort();
      if (!context.dead) for (const line of mine.values()) context.chart.removeSeries(line.series);
    };
    // eslint-disable-next-line
  }, [context, symbol, interval, key]);

  useEffect(() => load.current(), [closedAt]);
  useEffect(() => {
    if (context && !context.dead)
      for (const line of lines.current.values())
        line.series.setData(visible(line.data, since, until));
  }, [context, since, until]);
}

/** Other assets as lines; the price scale shows percentage while there is any. */
export function useCompare(
  context: Context | null,
  interval: string,
  compare: string[],
  since: number,
  until: number | null,
): void {
  const lines = useRef(new Map<string, Line>());
  const cut = useRef({ since, until });
  cut.current = { since, until };
  const key = compare.join(",");

  useEffect(() => {
    if (!context) return;
    const abort = new AbortController();
    const mine = new Map<string, Line>();
    lines.current = mine;
    for (const [index, symbol] of compare.entries()) {
      const series = context.chart.addSeries(LineSeries, {
        color: COLORS[(index + 1) % COLORS.length],
        lineWidth: 2,
        priceLineVisible: false,
        title: symbol.replace("-", "/"),
      });
      mine.set(symbol, { series, data: [] });
    }
    context.chart.priceScale("right").applyOptions({ mode: compare.length ? 2 : 0 });
    const fetchBars = async (symbol: string, limit: number) => {
      const body = await get<{ items: WireCandle[] }>(
        `/market/candles/${symbol}/${interval}?limit=${limit}`,
        abort.signal,
      );
      return body.items.map(toBar);
    };
    const read = async () => {
      for (const [symbol, line] of mine) {
        try {
          const last = line.data[line.data.length - 1]?.time;
          let bars = await fetchBars(symbol, last === undefined ? 500 : 3);
          // A hole since the last reading (failure, suspended computer): read it all again.
          if (last !== undefined && bars.length && bars[0].time > last)
            bars = await fetchBars(symbol, 500);
          if (context.dead || abort.signal.aborted) return;
          const points = new Map(line.data.map((p) => [p.time, p.value]));
          for (const bar of bars) points.set(bar.time as UTCTimestamp, bar.close);
          line.data = [...points].sort((a, b) => a[0] - b[0]).map(([time, value]) => ({ time, value }));
          line.series.setData(visible(line.data, cut.current.since, cut.current.until));
        } catch {
          // The next poll tries again.
        }
      }
    };
    void read();
    const timer = setInterval(() => void read(), 5000);
    return () => {
      clearInterval(timer);
      abort.abort();
      if (!context.dead) for (const line of mine.values()) context.chart.removeSeries(line.series);
    };
    // eslint-disable-next-line
  }, [context, interval, key]);

  useEffect(() => {
    if (context && !context.dead)
      for (const line of lines.current.values())
        line.series.setData(visible(line.data, since, until));
  }, [context, since, until]);
}
