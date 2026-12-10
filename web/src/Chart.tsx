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
import { type Drawing, DrawingLayer, type Point, type Shape, timeOf } from "./drawings.ts";
import { type Bar, decimalsOf, heikinAshi, mergeBars, reloadSeries, toBar, type WireCandle } from "./market.ts";
import { type Context, type Indicator, useCompare, useIndicators } from "./overlays.ts";

export type ChartKind = "candles" | "bars" | "line" | "area" | "heikin";
export type Tool = "cursor" | "erase" | Shape;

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

type Handle = {
  show: (count: number | null) => void;
  receive: (event: string, data: unknown) => void;
  abandon: () => void;
  layer: DrawingLayer;
  count: () => number;
};

export function Chart(props: {
  symbol: string;
  interval: string;
  kind: ChartKind;
  dark: boolean;
  indicators: Indicator[];
  compare: string[];
  tool: Tool;
  drawings: Drawing[];
  replay: boolean;
  /** Only the selected chart holds a live stream; the others poll (browser limit of 6). */
  streaming: boolean;
  onDrawings: (drawings: Drawing[]) => void;
  onToolDone: () => void;
}) {
  const { symbol, interval, kind, dark, replay } = props;
  const latestProps = useRef(props);
  latestProps.current = props;
  const handle = useRef<Handle | null>(null);
  const [context, setContext] = useState<Context | null>(null);
  const [closedAt, setClosedAt] = useState(0);
  const [since, setSince] = useState(0);
  const [cursor, setCursor] = useState<number | null>(null);
  const [until, setUntil] = useState<number | null>(null);
  const [total, setTotal] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [warning, setWarning] = useState("");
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
    let stale = false; // a gap that replay is holding back

    // During replay only the first `limit` candles exist for the screen.
    let limit: number | null = null;
    const derive = () => {
      const seen = limit === null ? bars : bars.slice(0, limit);
      return (shown = kind === "heikin" ? heikinAshi(seen) : seen);
    };
    const redraw = () => {
      derive();
      price.setData(shown.map((b) => priceData(kind, b)));
      volume.setData((limit === null ? bars : bars.slice(0, limit)).map(volumeData));
      setLatest(shown[shown.length - 1] ?? null);
      setTotal(bars.length);
      setSince(bars[0]?.time ?? 0);
    };

    const layer = new DrawingLayer(() => bars.map((b) => b.time), "#2962ff");
    price.attachPrimitive(layer);
    layer.set(latestProps.current.drawings, null);
    handle.current = {
      layer,
      receive: () => {},
      abandon: () => {
        start = null;
        layer.set(latestProps.current.drawings, null);
      },
      count: () => bars.length,
      show: (count) => {
        limit = count;
        redraw();
        setUntil(count === null ? null : (bars[count - 1]?.time ?? null));
        if (count === null && stale) void refresh();
      },
    };
    const live: Context = { chart, dead: false };
    setContext(live);

    // Two clicks make a shape; the second one follows the pointer until then.
    let start: Point | null = null;
    const pointAt = (x: number, y: number): Point | null => {
      const logical = chart.timeScale().coordinateToLogical(x);
      const value = price.coordinateToPrice(y);
      if (logical === null || value === null || !bars.length) return null;
      return { time: timeOf(bars.map((b) => b.time), logical), price: Number(value.toPrecision(10)) };
    };
    // Pointer events of the element, not the chart's click: the chart takes two quick
    // clicks as a double click and the second point of a shape would be lost.
    const element = host.current!;
    const inPricePane = (event: PointerEvent) => {
      const box = element.getBoundingClientRect();
      const x = event.clientX - box.left;
      const y = event.clientY - box.top;
      const inside = x <= chart.timeScale().width() && y <= chart.panes()[0].getHeight();
      return inside ? { x, y } : null;
    };
    let pressed: { x: number; y: number } | null = null;
    const down = (event: PointerEvent) => (pressed = inPricePane(event));
    const up = (event: PointerEvent) => {
      const { tool, drawings, onDrawings, onToolDone } = latestProps.current;
      const at = inPricePane(event);
      // A drag pans the chart; it is not a point.
      if (tool === "cursor" || !at || !pressed) return;
      if (Math.hypot(at.x - pressed.x, at.y - pressed.y) > 5) return;
      if (tool === "erase") {
        const found = layer.nearest(at.x, at.y, chart.timeScale().width());
        if (found >= 0) onDrawings(drawings.filter((_, i) => i !== found));
        return;
      }
      const point = pointAt(at.x, at.y);
      if (!point) return;
      if (tool === "hline") {
        onDrawings([...drawings, { kind: tool, a: point, b: point }]);
        onToolDone();
      } else if (!start) {
        start = point;
        layer.set(drawings, { kind: tool, a: point, b: point });
      } else {
        const done: Drawing = { kind: tool, a: start, b: point };
        start = null;
        // A measurement is a look, not a drawing: it stays only until the next tool.
        if (tool === "measure") layer.set(drawings, done);
        else onDrawings([...drawings, done]);
        onToolDone();
      }
    };
    const move = (event: PointerEvent) => {
      const { tool, drawings } = latestProps.current;
      const at = inPricePane(event);
      if (!start || !at || tool === "cursor" || tool === "erase") return;
      const point = pointAt(at.x, at.y);
      if (point) layer.set(drawings, { kind: tool, a: start, b: point });
    };
    element.addEventListener("pointerdown", down, true);
    element.addEventListener("pointerup", up, true);
    element.addEventListener("pointermove", move, true);
    const cancel = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      start = null;
      layer.set(latestProps.current.drawings, null);
      latestProps.current.onToolDone();
    };
    window.addEventListener("keydown", cancel);
    const load = async (before?: number) => {
      const query = before ? `&before=${new Date(before * 1000).toISOString()}` : "";
      const body = await get<{ items: WireCandle[] }>(
        `${path}?limit=${PAGE}${query}`,
        abort.signal,
      );
      if (!before && body.items.length) {
        const precision = Math.max(
          ...body.items.flatMap((c) => [c.high, c.low, c.close].map(decimalsOf)),
        );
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
        ({ bars, stale } = reloadSeries(bars, page, limit !== null));
        redraw();
        setState("ao vivo");
      } catch (error) {
        if (!abort.signal.aborted) setState(`indisponível (${(error as Error).message})`);
      } finally {
        busy = false;
      }
    };
    const older = async () => {
      if (busy || exhausted || limit !== null || !bars.length) return;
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
    void refresh();
    const receive = (event: string, data: unknown) => {
        // An empty chart (the first read failed) asks again instead of looking alive.
        if (!bars.length) {
          if (!busy) void refresh();
          return;
        }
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
        if (limit !== null && stale) return;
        const bar = toBar(data as WireCandle);
        const last = bars[bars.length - 1];
        if (bar.time < last.time) return;
        const step = bars.length > 1 ? last.time - bars[bars.length - 2].time : 0;
        if (step && bar.time - last.time > step) {
          void refresh();
          return;
        }
        if (bar.time === last.time) bars[bars.length - 1] = bar;
        else {
          bars.push(bar);
          setClosedAt(bar.time);
        }
        if (limit !== null) return; // replay keeps its own present
        const next = derive()[shown.length - 1];
        price.update(priceData(kind, next));
        volume.update(volumeData(bar));
        setLatest(next);
    };
    handle.current.receive = receive;

    chart.subscribeCrosshairMove((param) => {
      const at = param.time as number | undefined;
      setHover(at === undefined ? null : (shown.find((b) => b.time === at) ?? null));
    });
    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (range && range.from < 20) void older();
    });

    return () => {
      abort.abort();
      live.dead = true;
      handle.current = null;
      setContext(null);
      setUntil(null);
      setSince(0);
      setTotal(0);
      setCursor(null);
      window.removeEventListener("keydown", cancel);
      element.removeEventListener("pointerdown", down, true);
      element.removeEventListener("pointerup", up, true);
      element.removeEventListener("pointermove", move, true);
      chart.remove();
      setHover(null);
      setLatest(null);
      setState("carregando");
    };
  }, [symbol, interval, kind, dark]);

  useEffect(() => handle.current?.layer.set(props.drawings, null), [props.drawings, context]);
  useEffect(() => {
    // Back on the cursor, a finished measurement stays until another tool is picked.
    if (props.tool !== "cursor") handle.current?.abandon();
  }, [props.tool]);
  useIndicators(
    context,
    symbol,
    interval,
    props.indicators,
    closedAt,
    since,
    until,
    setWarning,
  );
  useCompare(context, interval, props.compare, since, until);

  // Live source of this chart: the event stream when selected, a light poll otherwise.
  useEffect(() => {
    if (!context) return;
    const abort = new AbortController();
    const receive = (event: string, data: unknown) => handle.current?.receive(event, data);
    if (props.streaming) {
      void follow(`/events/market/${symbol}/${interval}`, abort.signal, receive);
      return () => abort.abort();
    }
    const timer = setInterval(() => {
      get<{ items: WireCandle[] }>(`/market/candles/${symbol}/${interval}?limit=2`, abort.signal)
        .then((body) => {
          receive("status", { connected: true });
          for (const candle of body.items) receive("candle", candle);
        })
        .catch(() => !abort.signal.aborted && receive("status", { connected: false }));
    }, 3000);
    return () => {
      clearInterval(timer);
      abort.abort();
    };
  }, [context, props.streaming]);

  useEffect(() => {
    if (!replay) {
      setPlaying(false);
      setCursor(null);
    } else if (total)
      // Also after a change of asset or interval: it starts over once the candles arrive.
      setCursor((at) => at ?? Math.max(1, total - 200));
    else setPlaying(false);
  }, [replay, context, total]);
  useEffect(() => {
    if (state === "carregando") return;
    handle.current?.show(cursor);
  }, [cursor]);
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(
      () => setCursor((at) => (at === null || at >= total ? at : at + 1)),
      1000 / speed,
    );
    return () => clearInterval(timer);
  }, [playing, speed, total]);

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
        <span className={state === "ao vivo" && cursor === null ? "up" : "warn"}>
          ● {cursor === null ? state : "replay"}
        </span>
        {warning && <span className="warn">{warning}</span>}
        {cursor !== null && (
          <span className="replay">
            <input
              type="range"
              min={1}
              max={total}
              value={cursor}
              aria-label="Posição do replay"
              onChange={(e) => setCursor(Number(e.target.value))}
            />
            <button onClick={() => setPlaying(!playing)}>{playing ? "Pausar" : "Reproduzir"}</button>
            <button onClick={() => setCursor(Math.min(total, cursor + 1))}>Avançar</button>
            <select
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
              aria-label="Velocidade do replay"
            >
              {[1, 3, 10].map((v) => (
                <option key={v} value={v}>
                  {v} velas/s
                </option>
              ))}
            </select>
          </span>
        )}
      </div>
      <div
        className={props.tool === "cursor" ? "canvas" : "canvas drawing"}
        ref={host}
        tabIndex={0}
        aria-label={`Gráfico de preços de ${symbol}; os valores da vela aparecem na legenda acima`}
      />
    </div>
  );
}
