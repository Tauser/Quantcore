import { type FormEvent, useEffect, useState } from "react";

import { get, setToken } from "./api.ts";
import { Chart, type ChartKind } from "./Chart.tsx";
import { decimalsOf } from "./market.ts";

const INTERVALS = ["1s", "1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"];
const KINDS: [ChartKind, string][] = [
  ["candles", "Velas"],
  ["bars", "Barras"],
  ["line", "Linha"],
  ["area", "Área"],
  ["heikin", "Heikin Ashi"],
];
const WATCHLIST_MAX = 20;

type Cell = { symbol: string; interval: string };
type Ticker = { symbol: string; last: string; change_percent: string };

const DEFAULT_CELLS: Cell[] = [
  { symbol: "BTC-USDT", interval: "1m" },
  { symbol: "ETH-USDT", interval: "5m" },
  { symbol: "SOL-USDT", interval: "15m" },
  { symbol: "BNB-USDT", interval: "1h" },
];

// Only screen preferences go to the browser's storage, never market data or the token.
function usePreference<T>(key: string, initial: T): [T, (value: T) => void] {
  const [value, set] = useState<T>(() => {
    try {
      const stored = localStorage.getItem(`quantcore.${key}`);
      return stored === null ? initial : (JSON.parse(stored) as T);
    } catch {
      return initial;
    }
  });
  useEffect(() => localStorage.setItem(`quantcore.${key}`, JSON.stringify(value)), [key, value]);
  return [value, set];
}

function Login(props: { message: string; onEnter: (value: string) => void }) {
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    props.onEnter(String(new FormData(event.currentTarget).get("token")).trim());
  };
  return (
    <form className="login" onSubmit={submit}>
      <h1>QuantCore</h1>
      <p>
        Cole o token da API (<code>QUANTCORE_API_TOKEN</code> do arquivo <code>.env</code>). Ele fica
        apenas na memória desta aba.
      </p>
      <input name="token" type="password" aria-label="Token da API" autoComplete="off" required />
      <button type="submit">Entrar</button>
      {props.message && <p className="down">{props.message}</p>}
    </form>
  );
}

function Watchlist(props: {
  symbols: string[];
  active: string;
  onSelect: (symbol: string) => void;
  onRemove: (symbol: string) => void;
}) {
  const [tickers, setTickers] = useState<Record<string, Ticker>>({});
  const [failed, setFailed] = useState(false);
  const wanted = props.symbols.join(",");

  useEffect(() => {
    if (!wanted) return;
    const abort = new AbortController();
    const read = () =>
      get<{ items: Ticker[] }>(`/market/tickers?symbols=${wanted}`, abort.signal)
        .then((body) => {
          setTickers(Object.fromEntries(body.items.map((t) => [t.symbol, t])));
          setFailed(false);
        })
        .catch(() => !abort.signal.aborted && setFailed(true));
    void read();
    const timer = setInterval(read, 3000);
    return () => {
      clearInterval(timer);
      abort.abort();
    };
  }, [wanted]);

  return (
    <aside className="watchlist">
      <h2>Lista de ativos</h2>
      {failed && <p className="warn">Cotações indisponíveis; mostrando a última leitura.</p>}
      <ul>
        {props.symbols.map((symbol) => {
          const t = tickers[symbol];
          const percent = t ? Number(t.change_percent) : 0;
          return (
            <li key={symbol} className={symbol === props.active ? "selected" : ""}>
              <button className="row" onClick={() => props.onSelect(symbol)}>
                <span>{symbol.replace("-", "/")}</span>
                <span>{t ? Number(t.last).toFixed(decimalsOf(t.last)) : "—"}</span>
                <span className={percent >= 0 ? "up" : "down"}>
                  {t ? `${percent.toFixed(2)}%` : "—"}
                </span>
              </button>
              <button aria-label={`Remover ${symbol}`} onClick={() => props.onRemove(symbol)}>
                ×
              </button>
            </li>
          );
        })}
      </ul>
    </aside>
  );
}

function Panel() {
  const [cells, setCells] = usePreference<Cell[]>("cells", DEFAULT_CELLS);
  const [count, setCount] = usePreference("grid", 1);
  const [kind, setKind] = usePreference<ChartKind>("kind", "candles");
  const [dark, setDark] = usePreference("dark", true);
  const [watch, setWatch] = usePreference<string[]>(
    "watchlist",
    DEFAULT_CELLS.map((c) => c.symbol),
  );
  const [active, setActive] = useState(0);
  const [symbols, setSymbols] = useState<string[]>([]);
  const [search, setSearch] = useState("");

  const current = Math.min(active, count - 1);
  const cell = cells[current];
  const change = (patch: Partial<Cell>) =>
    setCells(cells.map((c, i) => (i === current ? { ...c, ...patch } : c)));

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);
  useEffect(() => {
    get<{ items: { symbol: string }[] }>("/market/symbols?limit=5000")
      .then((body) => setSymbols(body.items.map((s) => s.symbol)))
      .catch(() => setSymbols([]));
  }, []);

  const choose = (event: FormEvent) => {
    event.preventDefault();
    const typed = search.trim().toUpperCase().replace("/", "-");
    const found = symbols.find((s) => s === typed || s.replace("-", "") === typed);
    if (!found) return;
    change({ symbol: found });
    if (!watch.includes(found) && watch.length < WATCHLIST_MAX) setWatch([...watch, found]);
    setSearch("");
  };

  return (
    <div className="app">
      <header>
        <strong>QuantCore</strong>
        <form onSubmit={choose}>
          <input
            list="symbols"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Buscar ativo (ex.: BTCUSDT)"
            aria-label="Buscar ativo"
          />
          <datalist id="symbols">
            {symbols.map((s) => (
              <option key={s} value={s} />
            ))}
          </datalist>
        </form>
        <nav aria-label="Tempo gráfico">
          {INTERVALS.map((i) => (
            <button key={i} aria-pressed={cell.interval === i} onClick={() => change({ interval: i })}>
              {i}
            </button>
          ))}
        </nav>
        <select
          value={kind}
          onChange={(e) => setKind(e.target.value as ChartKind)}
          aria-label="Tipo de gráfico"
        >
          {KINDS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <nav aria-label="Grade de gráficos">
          {[1, 2, 4].map((n) => (
            <button key={n} aria-pressed={count === n} onClick={() => setCount(n)}>
              {n === 1 ? "▢" : n === 2 ? "▥" : "▦"}
            </button>
          ))}
        </nav>
        <button onClick={() => setDark(!dark)}>{dark ? "Tema claro" : "Tema escuro"}</button>
      </header>
      <main>
        <section className={`grid grid-${count}`}>
          {cells.slice(0, count).map((c, i) => (
            <div
              key={i}
              className={count > 1 && i === current ? "cell active" : "cell"}
              onPointerDown={() => setActive(i)}
            >
              <Chart symbol={c.symbol} interval={c.interval} kind={kind} dark={dark} />
            </div>
          ))}
        </section>
        <Watchlist
          symbols={watch}
          active={cell.symbol}
          onSelect={(symbol) => change({ symbol })}
          onRemove={(symbol) => setWatch(watch.filter((s) => s !== symbol))}
        />
      </main>
      <footer>
        Dados públicos da Binance Spot, só em memória. Somente leitura: nenhuma ordem é enviada.
        Nenhuma estratégia está aprovada.
      </footer>
    </div>
  );
}

export function App() {
  const [session, setSession] = useState<"out" | "in">("out");
  const [message, setMessage] = useState("");

  const enter = (value: string) => {
    setToken(value, () => {
      setSession("out");
      setMessage("Token recusado.");
    });
    get("/health")
      .then(() => {
        setMessage("");
        setSession("in");
      })
      .catch((error: Error) => setMessage(`Não foi possível entrar (${error.message}).`));
  };

  return session === "in" ? <Panel /> : <Login message={message} onEnter={enter} />;
}
