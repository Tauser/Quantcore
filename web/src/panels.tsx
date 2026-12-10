// Side panels of the market: book and tape, derivatives, screener and price alerts.
import { type FormEvent, useEffect, useRef, useState } from "react";

import { follow, get } from "./api.ts";
import { crossed, decimalsOf, type PriceAlert } from "./market.ts";

const clock = (iso: string) => new Date(iso).toLocaleTimeString("pt-BR");
const trimmed = (text: string) => Number(text).toFixed(decimalsOf(text));
const compact = (value: number) =>
  value.toLocaleString("pt-BR", { notation: "compact", maximumFractionDigits: 2 });
const pair = (symbol: string) => symbol.replace("-", "/");

type Book = { bids: [string, string][]; asks: [string, string][] };
type Trade = { at: string; price: string; quantity: string; buyer_is_maker: boolean };

function Levels(props: { rows: [string, string][]; side: "up" | "down"; deepest: number }) {
  return (
    <>
      {props.rows.map(([price, quantity]) => (
        <tr key={price}>
          <td className={props.side}>{trimmed(price)}</td>
          <td>
            <span
              className={`depth ${props.side}`}
              style={{ width: `${(Number(quantity) / props.deepest) * 100}%` }}
            />
            {Number(quantity).toFixed(5)}
          </td>
        </tr>
      ))}
    </>
  );
}

export function FlowPanel({ symbol }: { symbol: string }) {
  const [book, setBook] = useState<Book | null>(null);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    // The tape can bring dozens of trades a second: the screen takes them four times a second.
    let waiting: Trade[] = [];
    const timer = setInterval(() => {
      if (!waiting.length) return;
      const fresh = waiting.reverse();
      waiting = [];
      setTrades((shown) => [...fresh, ...shown].slice(0, 40));
    }, 250);
    void follow(`/events/flow/${symbol}`, abort.signal, (event, data) => {
      if (event === "status") setConnected((data as { connected: boolean }).connected);
      else if (event === "book") setBook(data as Book);
      else if (event === "trade") waiting.push(data as Trade);
    });
    return () => {
      clearInterval(timer);
      abort.abort();
      setBook(null);
      setTrades([]);
      setConnected(false);
    };
  }, [symbol]);

  const asks = book?.asks.slice(0, 10) ?? [];
  const bids = book?.bids.slice(0, 10) ?? [];
  const deepest = Math.max(1e-12, ...[...asks, ...bids].map(([, q]) => Number(q)));
  const top = book?.bids[0]?.[0];
  const offer = book?.asks[0]?.[0];
  const spread = top && offer ? (Number(offer) - Number(top)).toFixed(decimalsOf(top)) : null;
  return (
    <div>
      <h2>
        Livro · {pair(symbol)} <small className={connected ? "up" : "warn"}>●</small>
      </h2>
      <table>
        <tbody>
          <Levels rows={[...asks].reverse()} side="down" deepest={deepest} />
          <tr>
            <td colSpan={2} className="spread">
              {spread !== null ? `spread ${spread}` : "aguardando…"}
            </td>
          </tr>
          <Levels rows={bids} side="up" deepest={deepest} />
        </tbody>
      </table>
      <h2>Negócios</h2>
      <table>
        <tbody>
          {trades.map((t, i) => (
            <tr key={trades.length - i}>
              <td>{clock(t.at)}</td>
              <td className={t.buyer_is_maker ? "down" : "up"}>{trimmed(t.price)}</td>
              <td>{Number(t.quantity).toFixed(5)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type Derivatives = {
  mark_price: string;
  index_price: string;
  funding_rate: string;
  next_funding_at: string;
  open_interest: string;
  open_interest_history: { at: string; notional: string }[];
  funding_history: { at: string; rate: string }[];
  long_short: { at: string; ratio: string; long: string; short: string }[];
};
type Forced = { at: string; side: "BUY" | "SELL"; price: string; quantity: string };

function Spark({ values, label }: { values: number[]; label: string }) {
  if (values.length < 2) return null;
  const low = Math.min(...values);
  const range = Math.max(...values) - low || 1;
  const points = values
    .map((v, i) => `${(i / (values.length - 1)) * 100},${28 - ((v - low) / range) * 26}`)
    .join(" ");
  return (
    <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="spark" aria-label={label}>
      <polyline points={points} />
    </svg>
  );
}

export function DerivativesPanel({ symbol }: { symbol: string }) {
  const [data, setData] = useState<Derivatives | null>(null);
  const [problem, setProblem] = useState("");
  const [forced, setForced] = useState<Forced[]>([]);
  const [listening, setListening] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    const read = () =>
      get<Derivatives>(`/market/derivatives/${symbol}`, abort.signal)
        .then((body) => {
          setData(body);
          setProblem("");
        })
        .catch((error: Error) => {
          if (abort.signal.aborted) return;
          setProblem(
            error.message === "not_found"
              ? "Não há contrato perpétuo com este nome (alguns usam o prefixo 1000)."
              : `Indisponível (${error.message}).`,
          );
        });
    void read();
    const timer = setInterval(read, 15000);
    void follow(`/events/liquidations/${symbol}`, abort.signal, (event, body) => {
      if (event === "liquidation") setForced((shown) => [body as Forced, ...shown].slice(0, 30));
      else if (event === "status") setListening((body as { connected: boolean }).connected);
    });
    return () => {
      clearInterval(timer);
      abort.abort();
      setData(null);
      setForced([]);
      setListening(false);
      setProblem("");
    };
  }, [symbol]);

  const ratio = data?.long_short[data.long_short.length - 1];
  return (
    <div>
      <h2>Perpétuo USD-M · {pair(symbol)}</h2>
      {problem && <p className="warn">{problem}</p>}
      {data && (
        <>
          <dl>
            <dt>Preço de marcação</dt>
            <dd>{trimmed(data.mark_price)}</dd>
            <dt>Índice</dt>
            <dd>{trimmed(data.index_price)}</dd>
            <dt>Funding</dt>
            <dd className={Number(data.funding_rate) >= 0 ? "up" : "down"}>
              {(Number(data.funding_rate) * 100).toFixed(4)}% às {clock(data.next_funding_at)}
            </dd>
            <dt>Open interest</dt>
            <dd>{compact(Number(data.open_interest))}</dd>
            {ratio && (
              <>
                <dt>Contas long / short</dt>
                <dd>
                  {(Number(ratio.long) * 100).toFixed(1)}% /{" "}
                  {(Number(ratio.short) * 100).toFixed(1)}%
                </dd>
              </>
            )}
          </dl>
          <h3>Open interest, últimas 8 h (valor)</h3>
          <Spark
            label="Open interest"
            values={data.open_interest_history.map((p) => Number(p.notional))}
          />
          <h3>Funding, últimos {data.funding_history.length} períodos</h3>
          <Spark label="Funding" values={data.funding_history.map((p) => Number(p.rate))} />
          <h3>Razão long/short, últimas 8 h</h3>
          <Spark label="Long/short" values={data.long_short.map((p) => Number(p.ratio))} />
        </>
      )}
      <h3>Liquidações desde que a aba foi aberta</h3>
      {!listening && <p className="warn">Sem conexão com o fluxo de liquidações.</p>}
      {listening && forced.length === 0 && <p>Nenhuma publicada ainda.</p>}
      <table>
        <tbody>
          {forced.map((f, i) => (
            <tr key={forced.length - i}>
              <td>{clock(f.at)}</td>
              <td className={f.side === "SELL" ? "down" : "up"}>
                {f.side === "SELL" ? "long" : "short"}
              </td>
              <td>{trimmed(f.price)}</td>
              <td>{Number(f.quantity)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="note">
        Dados USD-M só para observação (ADR 0008). A corretora publica apenas parte das liquidações.
      </p>
    </div>
  );
}

type Row = { symbol: string; last: string; change_percent: string; quote_volume: string };

export function ScreenerPanel(props: { onSelect: (symbol: string) => void }) {
  const [sort, setSort] = useState("volume");
  const [quote, setQuote] = useState("USDT");
  const [minimum, setMinimum] = useState("1000000");
  const [rows, setRows] = useState<Row[]>([]);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    const abort = new AbortController();
    const read = () =>
      get<{ items: Row[] }>(
        `/market/screener?quote=${quote}&sort=${sort}&min_volume=${minimum}&limit=50`,
        abort.signal,
      )
        .then((body) => {
          setRows(body.items);
          setProblem("");
        })
        .catch((error: Error) => !abort.signal.aborted && setProblem(error.message));
    void read();
    const timer = setInterval(read, 60000);
    return () => {
      clearInterval(timer);
      abort.abort();
    };
  }, [sort, quote, minimum]);

  return (
    <div>
      <h2>Rastreador (24 h)</h2>
      <div className="filters">
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Ordenar">
          <option value="volume">Maior volume</option>
          <option value="gainers">Maiores altas</option>
          <option value="losers">Maiores baixas</option>
        </select>
        <select value={quote} onChange={(e) => setQuote(e.target.value)} aria-label="Moeda">
          {["USDT", "USDC", "BRL", "BTC"].map((q) => (
            <option key={q}>{q}</option>
          ))}
        </select>
        <select value={minimum} onChange={(e) => setMinimum(e.target.value)} aria-label="Volume">
          <option value="0">Qualquer volume</option>
          <option value="1000000">Volume ≥ 1 milhão</option>
          <option value="10000000">Volume ≥ 10 milhões</option>
        </select>
      </div>
      {problem && <p className="warn">Indisponível ({problem}).</p>}
      <table>
        <tbody>
          {rows.map((row) => (
            <tr key={row.symbol}>
              <td>
                <button onClick={() => props.onSelect(row.symbol)}>{pair(row.symbol)}</button>
              </td>
              <td>{trimmed(row.last)}</td>
              <td className={Number(row.change_percent) >= 0 ? "up" : "down"}>
                {Number(row.change_percent).toFixed(2)}%
              </td>
              <td>{compact(Number(row.quote_volume))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const ALERTS_MAX = 20;

/** Watches the alert prices while the panel is open; each alert fires once. */
export function useAlerts(
  alerts: PriceAlert[],
  onChange: (alerts: PriceAlert[]) => void,
): string {
  const [problem, setProblem] = useState("");
  const latest = useRef({ alerts, onChange });
  latest.current = { alerts, onChange };
  const wanted = [...new Set(alerts.filter((a) => !a.firedAt).map((a) => a.symbol))].join(",");

  useEffect(() => {
    if (!wanted) return;
    const abort = new AbortController();
    const timer = setInterval(() => {
      get<{ items: { symbol: string; last: string }[] }>(
        `/market/tickers?symbols=${wanted}`,
        abort.signal,
      )
        .then((body) => {
          const prices = new Map(body.items.map((t) => [t.symbol, Number(t.last)]));
          const missing = wanted.split(",").filter((symbol) => !prices.has(symbol));
          setProblem(missing.length ? `Sem cotação para ${missing.map(pair).join(", ")}.` : "");
          let fired = false;
          const next = latest.current.alerts.map((alert) => {
            const price = prices.get(alert.symbol);
            if (alert.firedAt || price === undefined || !crossed(alert, price)) return alert;
            fired = true;
            if (typeof Notification !== "undefined" && Notification.permission === "granted")
              new Notification(`${pair(alert.symbol)} em ${price}`);
            return { ...alert, firedAt: new Date().toISOString() };
          });
          if (fired) latest.current.onChange(next);
        })
        .catch(
          () =>
            !abort.signal.aborted && setProblem("Alertas sem cotação agora: não estão sendo verificados."),
        );
    }, 3000);
    return () => {
      clearInterval(timer);
      abort.abort();
      setProblem("");
    };
  }, [wanted]);
  return problem;
}

export function AlertsPanel(props: {
  symbol: string;
  alerts: PriceAlert[];
  problem: string;
  onChange: (alerts: PriceAlert[]) => void;
}) {
  const [price, setPrice] = useState("");
  const [direction, setDirection] = useState("above");
  const add = (event: FormEvent) => {
    event.preventDefault();
    const target = Number(price.replace(",", "."));
    if (!(target > 0) || props.alerts.length >= ALERTS_MAX) return;
    if (typeof Notification !== "undefined" && Notification.permission === "default")
      void Notification.requestPermission();
    props.onChange([
      ...props.alerts,
      { symbol: props.symbol, above: direction === "above", price: target },
    ]);
    setPrice("");
  };
  return (
    <div>
      <h2>Alertas de preço</h2>
      <form className="filters" onSubmit={add}>
        <strong>{pair(props.symbol)}</strong>
        <select value={direction} onChange={(e) => setDirection(e.target.value)} aria-label="Condição">
          <option value="above">subir até</option>
          <option value="below">cair até</option>
        </select>
        <input
          value={price}
          onChange={(e) => setPrice(e.target.value)}
          inputMode="decimal"
          aria-label="Preço do alerta"
          placeholder="preço"
          size={9}
        />
        <button type="submit">Criar</button>
      </form>
      {props.problem && <p className="warn">{props.problem}</p>}
      <ul className="alerts">
        {props.alerts.map((a, i) => (
          <li key={i}>
            <span className={a.firedAt ? "warn" : ""}>
              {pair(a.symbol)} {a.above ? "≥" : "≤"} {a.price}
              {a.firedAt && ` · disparou às ${clock(a.firedAt)}`}
            </span>
            <button
              aria-label="Remover alerta"
              onClick={() => props.onChange(props.alerts.filter((_, index) => index !== i))}
            >
              ×
            </button>
          </li>
        ))}
      </ul>
      <p className="note">Os alertas só são verificados com o painel aberto.</p>
    </div>
  );
}
