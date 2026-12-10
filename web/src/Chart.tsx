import {
  AreaSeries,
  BarSeries,
  CandlestickSeries,
  ColorType,
  createChart,
  HistogramSeries,
  type IChartApi,
  type ISeriesApi,
  LineSeries,
  type SeriesType,
  TickMarkType,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";

import { follow, get } from "./api.ts";
import { type Bar, decimalsOf, heikinAshi, mergeBars, toBar, type WireCandle } from "./market.ts";

export type ChartKind = "candles" | "bars" | "line" | "area" | "heikin";

const PAGE = 500;
const UP = "#089981";
const DOWN = "#f23645";

const priceData = (kind: ChartKind, b: Bar) =>
  kind === "line" || kind === "area"
    ? { time: b.time as UTCTimestamp, value: b.close }
    : { time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close };

const volumeData = (b: Bar) => ({
  time: b.time as UTCTimestamp,
  value: b.volume,
  color: b.close >= b.open ? `${UP}66` : `${DOWN}66`,
});

// The data is in UTC; the screen shows the computer's own time zone.
const local = (time: Time, options: Intl.DateTimeFormatOptions) =>
  new Date((time as number) * 1000).toLocaleString("pt-BR", options);

const tick = (time: Time, type: TickMarkType) => {
  if (type === TickMarkType.Year) return local(time, { year: "numeric" });
  if (type === TickMarkType.Month) return local(time, { month: "short" });
  if (type === TickMarkType.DayOfMonth) return local(time, { day: "2-digit", month: "short" });
  if (type === TickMarkType.Time) return local(time, { hour: "2-digit", minute: "2-digit" });
  return local(time, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
};

function addPriceSeries(chart: IChartApi, kind: ChartKind): ISeriesApi<SeriesType> {
  const direction = { upColor: UP, downColor: DOWN };
  if (kind === "line") return chart.addSeries(LineSeries, { color: "#2962ff" });
  if (kind === "area")
    return chart.addSeries(AreaSeries, { lineColor: "#2962ff", topColor: "#2962ff55" });
  if (kind === "bars") return chart.addSeries(BarSeries, direction);
  return chart.addSeries(CandlestickSeries, {
    ...direction,
    wickUpColor: UP,
    wickDownColor: DOWN,
    borderVisible: false,
  });
}

export function Chart(props: {
  symbol: string;
  interval: string;
  kind: ChartKind;
  dark: boolean;
}) {
  const { symbol, interval, kind, dark } = props;
  const host = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<Bar | null>(null);
  const [latest, setLatest] = useState<Bar | null>(null);
  const [state, setState] = useState("carregando");
  const [places, setPlaces] = useState(2);

  useEffect(() => {
    const text = dark ? "#b2b5be" : "#131722";
    const grid = dark ? "#2a2e39" : "#e0e3eb";
    const chart = createChart(host.current!, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: dark ? "#131722" : "#ffffff" },
        textColor: text,
        attributionLogo: true,
      },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      localization: {
        locale: "pt-BR",
        timeFormatter: (time: Time) => local(time, { dateStyle: "short", timeStyle: "medium" }),
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: interval === "1s",
        tickMarkFormatter: tick,
      },
      crosshair: { mode: 0 },
    });
    const price = addPriceSeries(chart, kind);
    const volume = chart.addSeries(HistogramSeries, {
      priceScaleId: "volume",
      priceFormat: { type: "volume" },
      lastValueVisible: false,
      priceLineVisible: false,
    });
    price.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.22 } });
    chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });

    const abort = new AbortController();
    const path = `/market/candles/${symbol}/${interval}`;
    let bars: Bar[] = [];
    let shown: Bar[] = [];
    let busy = true;
    let exhausted = false;

    const derive = () => (shown = kind === "heikin" ? heikinAshi(bars) : bars);
    const redraw = () => {
      derive();
      price.setData(shown.map((b) => priceData(kind, b)));
      volume.setData(bars.map(volumeData));
      setLatest(shown[shown.length - 1] ?? null);
    };
    const load = async (before?: number) => {
      const query = before ? `&before=${new Date(before * 1000).toISOString()}` : "";
      const body = await get<{ items: WireCandle[] }>(
        `${path}?limit=${PAGE}${query}`,
        abort.signal,
      );
      if (!before && body.items.length) {
        const precision = decimalsOf(body.items[body.items.length - 1].close);
        setPlaces(precision);
        price.applyOptions({
          priceFormat: { type: "price", precision, minMove: 10 ** -precision },
        });
      }
      return body.items.map(toBar);
    };
    // Reloads the latest page: first view, and again whenever the stream may have a gap.
    const refresh = async () => {
      busy = true;
      try {
        const page = await load();
        const contiguous = bars.length && page.length && page[0].time <= bars[bars.length - 1].time;
        bars = contiguous ? mergeBars(bars, page) : page;
        redraw();
        setState("ao vivo");
      } catch (error) {
        if (!abort.signal.aborted) setState(`indisponível (${(error as Error).message})`);
      } finally {
        busy = false;
      }
    };
    const older = async () => {
      if (busy || exhausted || !bars.length) return;
      busy = true;
      try {
        const page = await load(bars[0].time);
        exhausted = page.length === 0;
        bars = mergeBars(page, bars);
        redraw();
      } catch {
        // The next scroll tries again.
      } finally {
        busy = false;
      }
    };

    let lost = false;
    void refresh().then(() =>
      follow(`/events/market/${symbol}/${interval}`, abort.signal, (event, data) => {
        if (event === "status") {
          const connected = (data as { connected: boolean }).connected;
          if (!connected) {
            lost = true;
            setState("reconectando");
          } else if (lost) {
            lost = false;
            void refresh();
          } else setState("ao vivo");
          return;
        }
        if (event !== "candle" || busy || !bars.length) return;
        const bar = toBar(data as WireCandle);
        const last = bars[bars.length - 1];
        if (bar.time < last.time) return;
        const step = bars.length > 1 ? last.time - bars[bars.length - 2].time : 0;
        if (step && bar.time - last.time > step) {
          void refresh();
          return;
        }
        if (bar.time === last.time) bars[bars.length - 1] = bar;
        else bars.push(bar);
        const next = derive()[shown.length - 1];
        price.update(priceData(kind, next));
        volume.update(volumeData(bar));
        setLatest(next);
      }),
    );

    chart.subscribeCrosshairMove((param) => {
      const at = param.time as number | undefined;
      setHover(at === undefined ? null : (shown.find((b) => b.time === at) ?? null));
    });
    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (range && range.from < 20) void older();
    });

    return () => {
      abort.abort();
      chart.remove();
      setHover(null);
      setLatest(null);
      setState("carregando");
    };
  }, [symbol, interval, kind, dark]);

  const bar = hover ?? latest;
  const change = bar && bar.open ? ((bar.close - bar.open) / bar.open) * 100 : 0;
  return (
    <div className="chart">
      <div className="legend">
        <strong>
          {symbol.replace("-", "/")} · {interval}
        </strong>
        {bar && (
          <span className={change >= 0 ? "up" : "down"}>
            A {bar.open.toFixed(places)} M {bar.high.toFixed(places)} m {bar.low.toFixed(places)} F{" "}
            {bar.close.toFixed(places)} ({change.toFixed(2)}%) Vol{" "}
            {bar.volume.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}
          </span>
        )}
        <span className={state === "ao vivo" ? "up" : "warn"}>● {state}</span>
      </div>
      <div className="canvas" ref={host} />
    </div>
  );
}
