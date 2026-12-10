import { type FormEvent, useEffect, useState } from "react";

import { get, setToken } from "./api.ts";
import { Chart, type ChartKind, type Tool } from "./Chart.tsx";
import type { Drawing } from "./drawings.ts";
import { decimalsOf, type PriceAlert } from "./market.ts";
import type { Indicator } from "./overlays.ts";
import { IntelligencePage, LabPage, PaperPage } from "./pages.tsx";
import { AlertsPanel, DerivativesPanel, FlowPanel, ScreenerPanel, useAlerts } from "./panels.tsx";

const INTERVALS = ["1s", "1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"];
const KINDS: [ChartKind, string][] = [
  ["candles", "Velas"],
  ["bars", "Barras"],
  ["line", "Linha"],
  ["area", "Área"],
  ["heikin", "Heikin Ashi"],
];
const WATCHLIST_MAX = 20;
const INDICATORS_MAX = 8;
const TABS = [
  ["watch", "Ativos"],
  ["flow", "Livro"],
  ["derivatives", "Derivativos"],
  ["screener", "Rastreador"],
  ["alerts", "Alertas"],
] as const;
type Tab = (typeof TABS)[number][0];
const VIEWS = [
  ["chart", "Gráfico"],
  ["intel", "Inteligência"],
  ["paper", "Paper"],
  ["lab", "Laboratório"],
] as const;
type View = (typeof VIEWS)[number][0];
const COMPARE_MAX = 3;
const TOOLS: [Tool, string, string][] = [
  ["cursor", "↖", "Cursor"],
  ["trend", "╱", "Linha de tendência"],
  ["hline", "―", "Linha horizontal"],
  ["fib", "Fib", "Retração de Fibonacci"],
  ["rect", "▭", "Retângulo"],
  ["measure", "⇕", "Medir variação"],
  ["erase", "⌫", "Apagar um desenho (clique nele)"],
];

type Listed = { name: string; overlay: boolean; parameters: Record<string, string> };

type Cell = { symbol: string; interval: string };
// Stable empties: a new array on every render would redraw the chart layers.
const NONE: string[] = [];
const EMPTY: Drawing[] = [];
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
      {props.message && (
        <p className="down" role="alert">
          {props.message}
        </p>
      )}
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
    <div>
      <h2>Lista de ativos</h2>
      {failed && <p className="warn">Cotações indisponíveis; mostrando a última leitura.</p>}
      <ul>
        {props.symbols.map((symbol) => {
          const t = tickers[symbol];
          const percent = t ? Number(t.change_percent) : 0;
          return (
            <li key={symbol} className={symbol === props.active ? "selected" : ""}>
              <button
                className="row"
                aria-current={symbol === props.active}
                onClick={() => props.onSelect(symbol)}
              >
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
    </div>
  );
}

function Chips(props: { active: Indicator[]; onChange: (active: Indicator[]) => void }) {
  const patch = (index: number, params: Record<string, string>) =>
    props.onChange(props.active.map((item, i) => (i === index ? { ...item, params } : item)));
  return (
    <>
      {props.active.map((item, index) => (
        <span className="chip" key={index}>
          {item.name}
          {Object.entries(item.params).map(([key, value]) => (
            <input
              key={`${key}:${value}`}
              defaultValue={value}
              title={key}
              aria-label={`${item.name}: ${key}`}
              onBlur={(e) =>
                e.target.value !== value && patch(index, { ...item.params, [key]: e.target.value })
              }
              onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
            />
          ))}
          <button
            aria-label={`Remover ${item.name}`}
            onClick={() => props.onChange(props.active.filter((_, i) => i !== index))}
          >
            ×
          </button>
        </span>
      ))}
    </>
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
  const [indicators, setIndicators] = usePreference<Indicator[]>("indicators", []);
  const [drawings, setDrawings] = usePreference<Record<string, Drawing[]>>("drawings", {});
  const [compare, setCompare] = useState<string[]>([]);
  const [versus, setVersus] = useState("");
  const [tool, setTool] = useState<Tool>("cursor");
  const [replay, setReplay] = useState(false);
  const [listed, setListed] = useState<Listed[]>([]);
  const [tab, setTab] = usePreference<Tab>("tab", "watch");
  const [alerts, setAlerts] = usePreference<PriceAlert[]>("alerts", []);
  const alertProblem = useAlerts(alerts, setAlerts);
  const [view, setView] = usePreference<View>("view", "chart");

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
    get<Listed[]>("/market/indicators")
      .then(setListed)
      .catch(() => setListed([]));
  }, []);

  const find = (typed: string) => {
    const wanted = typed.trim().toUpperCase().replace("/", "-");
    return symbols.find((s) => s === wanted || s.replace("-", "") === wanted);
  };
  const add = (name: string) => {
    const found = listed.find((i) => i.name === name);
    if (found && indicators.length < INDICATORS_MAX)
      setIndicators([
        ...indicators,
        { name, overlay: found.overlay, params: { ...found.parameters } },
      ]);
  };
  const addCompare = (event: FormEvent) => {
    event.preventDefault();
    const found = find(versus);
    if (found && !compare.includes(found) && compare.length < COMPARE_MAX)
      setCompare([...compare, found]);
    setVersus("");
  };

  const show = (symbol: string) => {
    change({ symbol });
    if (!watch.includes(symbol) && watch.length < WATCHLIST_MAX) setWatch([...watch, symbol]);
  };
  const fired = alerts.filter((a) => a.firedAt).length;

  const choose = (event: FormEvent) => {
    event.preventDefault();
    const found = find(search);
    if (!found) return;
    show(found);
    setSearch("");
  };

  return (
    <div className="app">
      <header>
        <h1 className="brand">QuantCore</h1>
        <nav aria-label="Telas">
          {VIEWS.map(([value, label]) => (
            <button key={value} aria-pressed={view === value} onClick={() => setView(value)}>
              {label}
            </button>
          ))}
        </nav>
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
        <button onClick={() => setDark(!dark)}>{dark ? "Tema claro" : "Tema escuro"}</button>
        <div className={view === "chart" ? "chart-tools" : "hidden"}>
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
            <button
              key={n}
              aria-pressed={count === n}
              aria-label={n === 1 ? "Um gráfico" : `${n} gráficos`}
              onClick={() => setCount(n)}
            >
              {n === 1 ? "▢" : n === 2 ? "▥" : "▦"}
            </button>
          ))}
        </nav>
        <select value="" onChange={(e) => add(e.target.value)} aria-label="Adicionar indicador">
          <option value="">+ Indicador</option>
          {listed.map((i) => (
            <option key={i.name} value={i.name}>
              {i.name}
            </option>
          ))}
        </select>
        <form onSubmit={addCompare}>
          <input
            list="symbols"
            value={versus}
            onChange={(e) => setVersus(e.target.value)}
            placeholder="Comparar com…"
            aria-label="Comparar com"
          />
        </form>
        <button aria-pressed={replay} onClick={() => setReplay(!replay)}>
          Replay
        </button>
        <Chips active={indicators} onChange={setIndicators} />
        {compare.map((s) => (
          <span className="chip" key={s}>
            vs {s.replace("-", "/")}
            <button
              aria-label={`Parar de comparar ${s}`}
              onClick={() => setCompare(compare.filter((c) => c !== s))}
            >
              ×
            </button>
          </span>
        ))}
        </div>
      </header>
      {view === "intel" && <IntelligencePage symbol={cell.symbol} />}
      {view === "paper" && <PaperPage />}
      {view === "lab" && <LabPage />}
      {view === "chart" && (
      <main>
        <nav className="tools" aria-label="Ferramentas de desenho">
          {TOOLS.map(([value, icon, label]) => (
            <button
              key={value}
              title={label}
              aria-label={label}
              aria-pressed={tool === value}
              onClick={() => setTool(value)}
            >
              {icon}
            </button>
          ))}
          <button
            title="Apagar todos os desenhos deste ativo"
            aria-label="Apagar todos os desenhos deste ativo"
            onClick={() => setDrawings({ ...drawings, [cell.symbol]: [] })}
          >
            🗑
          </button>
        </nav>
        <section className={`grid grid-${count}`}>
          {cells.slice(0, count).map((c, i) => (
            <div
              key={i}
              className={count > 1 && i === current ? "cell active" : "cell"}
              role="group"
              aria-label={`Gráfico ${i + 1}: ${c.symbol} ${c.interval}`}
              onPointerDown={() => setActive(i)}
              onFocus={() => setActive(i)}
            >
              <Chart
                symbol={c.symbol}
                interval={c.interval}
                kind={kind}
                dark={dark}
                indicators={indicators}
                compare={i === current ? compare : NONE}
                tool={tool}
                drawings={drawings[c.symbol] ?? EMPTY}
                replay={replay && i === current}
                streaming={i === current}
                onDrawings={(next) => setDrawings({ ...drawings, [c.symbol]: next })}
                onToolDone={() => setTool("cursor")}
              />
            </div>
          ))}
        </section>
        <aside className="side">
          <nav aria-label="Painéis">
            {TABS.map(([value, label]) => (
              <button key={value} aria-pressed={tab === value} onClick={() => setTab(value)}>
                {label}
                {value === "alerts" && fired > 0 && <span className="badge">{fired}</span>}
              </button>
            ))}
          </nav>
          {tab === "watch" && (
            <Watchlist
              symbols={watch}
              active={cell.symbol}
              onSelect={(symbol) => change({ symbol })}
              onRemove={(symbol) => setWatch(watch.filter((s) => s !== symbol))}
            />
          )}
          {tab === "flow" && <FlowPanel symbol={cell.symbol} />}
          {tab === "derivatives" && <DerivativesPanel symbol={cell.symbol} />}
          {tab === "screener" && <ScreenerPanel onSelect={show} />}
          {tab === "alerts" && (
            <AlertsPanel
              symbol={cell.symbol}
              alerts={alerts}
              problem={alertProblem}
              onChange={setAlerts}
            />
          )}
        </aside>
      </main>
      )}
      <div className="sr-only" aria-live="assertive">
        {fired > 0 && `${fired} alerta(s) de preço disparado(s)`}
      </div>
      <footer>
        Dados públicos da Binance (Spot e USD-M), só em memória. Somente leitura: nenhuma ordem é enviada.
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
