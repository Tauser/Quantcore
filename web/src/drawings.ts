// Drawings of the user: geometry (pure, tested in Node) and the canvas layer of the chart.
// A point is kept as time and price, so it survives zoom, scrolling and a change of interval.
import type {
  IChartApi,
  IPrimitivePaneRenderer,
  ISeriesApi,
  ISeriesPrimitive,
  Logical,
  SeriesAttachedParameter,
  SeriesType,
  Time,
} from "lightweight-charts";

export type Point = { time: number; price: number };
export type Shape = "trend" | "hline" | "fib" | "rect" | "measure";
export type Drawing = { kind: Shape; a: Point; b: Point };

export const FIB_RATIOS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

/** Fractional bar index of a time, extrapolated with the nearest step outside the data. */
export function logicalOf(times: readonly number[], time: number): number {
  const last = times.length - 1;
  if (last < 1) return 0;
  let low = 0;
  let high = last;
  while (high - low > 1) {
    const middle = (low + high) >> 1;
    if (times[middle] <= time) low = middle;
    else high = middle;
  }
  return low + (time - times[low]) / (times[high] - times[low]);
}

export function timeOf(times: readonly number[], logical: number): number {
  const last = times.length - 1;
  if (last < 1) return times[0] ?? 0;
  const low = Math.min(Math.max(Math.floor(logical), 0), last - 1);
  return times[low] + (logical - low) * (times[low + 1] - times[low]);
}

export function distanceToSegment(
  x: number,
  y: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const length = dx * dx + dy * dy;
  const t = length ? Math.min(1, Math.max(0, ((x - x1) * dx + (y - y1) * dy) / length)) : 0;
  return Math.hypot(x - x1 - t * dx, y - y1 - t * dy);
}

type Segment = [number, number, number, number];
type Placed = { segments: Segment[]; labels: [string, number, number][]; area?: Segment };

export class DrawingLayer implements ISeriesPrimitive<Time> {
  drawings: Drawing[] = [];
  draft: Drawing | null = null;
  private chart: IChartApi | null = null;
  private series: ISeriesApi<SeriesType> | null = null;
  private redraw: () => void = () => {};
  private readonly times: () => number[];
  private readonly color: string;

  constructor(times: () => number[], color: string) {
    this.times = times;
    this.color = color;
  }

  attached(params: SeriesAttachedParameter<Time>): void {
    this.chart = params.chart as IChartApi;
    this.series = params.series as ISeriesApi<SeriesType>;
    this.redraw = params.requestUpdate;
  }

  set(drawings: Drawing[], draft: Drawing | null): void {
    this.drawings = drawings;
    this.draft = draft;
    this.redraw();
  }

  private place(drawing: Drawing, width: number): Placed | null {
    const x = (time: number) =>
      this.chart!.timeScale().logicalToCoordinate(logicalOf(this.times(), time) as Logical);
    const y = (price: number) => this.series!.priceToCoordinate(price);
    const { kind, a, b } = drawing;
    const y1 = y(a.price);
    if (y1 === null) return null;
    if (kind === "hline")
      return { segments: [[0, y1, width, y1]], labels: [[String(a.price), 4, y1 - 4]] };
    const x1 = x(a.time);
    const x2 = x(b.time);
    const y2 = y(b.price);
    if (x1 === null || x2 === null || y2 === null) return null;
    if (kind === "trend") return { segments: [[x1, y1, x2, y2]], labels: [] };
    if (kind === "fib") {
      const segments: Segment[] = [];
      const labels: [string, number, number][] = [];
      for (const ratio of FIB_RATIOS) {
        const price = b.price + (a.price - b.price) * ratio;
        const level = y(price);
        if (level === null) continue;
        segments.push([Math.min(x1, x2), level, Math.max(x1, x2), level]);
        const text = `${(ratio * 100).toFixed(1)}% ${price.toPrecision(7)}`;
        labels.push([text, Math.min(x1, x2) + 4, level - 3]);
      }
      return { segments, labels };
    }
    const segments: Segment[] = [
      [x1, y1, x2, y1],
      [x2, y1, x2, y2],
      [x2, y2, x1, y2],
      [x1, y2, x1, y1],
    ];
    const labels: [string, number, number][] = [];
    if (kind === "measure") {
      const percent = ((b.price - a.price) / a.price) * 100;
      const bars = Math.round(logicalOf(this.times(), b.time) - logicalOf(this.times(), a.time));
      const delta = (b.price - a.price).toPrecision(6);
      labels.push([`${delta} (${percent.toFixed(2)}%) · ${bars} velas`, x2 + 6, y2]);
    }
    return { segments, labels, area: [x1, y1, x2, y2] };
  }

  /** Index of the saved drawing closest to a pixel, within reach of the pointer. */
  nearest(x: number, y: number, width: number): number {
    let best = -1;
    let reach = 8;
    this.drawings.forEach((drawing, index) => {
      for (const segment of this.place(drawing, width)?.segments ?? []) {
        const distance = distanceToSegment(x, y, ...segment);
        if (distance < reach) {
          reach = distance;
          best = index;
        }
      }
    });
    return best;
  }

  paneViews() {
    const renderer: IPrimitivePaneRenderer = {
      draw: (target) =>
        target.useMediaCoordinateSpace(({ context, mediaSize }) => {
          if (!this.chart) return;
          context.strokeStyle = this.color;
          context.fillStyle = this.color;
          context.lineWidth = 1.5;
          context.font = "11px system-ui, sans-serif";
          for (const drawing of [...this.drawings, ...(this.draft ? [this.draft] : [])]) {
            const placed = this.place(drawing, mediaSize.width);
            if (!placed) continue;
            if (placed.area) {
              const [x1, y1, x2, y2] = placed.area;
              context.globalAlpha = 0.12;
              context.fillRect(x1, y1, x2 - x1, y2 - y1);
              context.globalAlpha = 1;
            }
            context.beginPath();
            for (const [x1, y1, x2, y2] of placed.segments) {
              context.moveTo(x1, y1);
              context.lineTo(x2, y2);
            }
            context.stroke();
            for (const [text, x, y] of placed.labels) context.fillText(text, x, y);
          }
        }),
    };
    return [{ renderer: () => renderer }];
  }
}
