// Screens beyond the chart: intelligence, paper accounts and the research laboratory.
// Everything shown comes from the API; what it does not hold is said to be unavailable.
import { type ReactNode, useEffect, useState } from "react";

import { get } from "./api.ts";

function useLoad<T>(path: string | null, every = 60000): { data: T | null; error: string } {
  const [state, setState] = useState<{ data: T | null; error: string }>({ data: null, error: "" });
  useEffect(() => {
    setState({ data: null, error: "" });
    if (!path) return;
    const abort = new AbortController();
    const read = () =>
      get<T>(path, abort.signal)
        .then((data) => setState({ data, error: "" }))
        .catch(
          (e: Error) => !abort.signal.aborted && setState((s) => ({ data: s.data, error: e.message })),
        );
    void read();
    const timer = setInterval(read, every);
    return () => {
      clearInterval(timer);
      abort.abort();
    };
  }, [path, every]);
  return state;
}

const when = (iso: string) => new Date(iso).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
const day = (iso: string) => new Date(iso).toLocaleDateString("pt-BR", { timeZone: "UTC" });
const round = (text: string, places = 2) =>
  Number(text).toLocaleString("pt-BR", { maximumFractionDigits: places });

const WORDS: Record<string, string> = {
  uptrend: "alta",
  downtrend: "baixa",
  range: "lateral",
  transition: "transição",
  positive: "positivo",
  negative: "negativo",
  neutral: "neutro",
  low: "baixa",
  normal: "normal",
  high: "alta",
  between_levels: "entre níveis",
  no_breakout: "sem rompimento",
  retest_down: "reteste para baixo",
  retest_up: "reteste para cima",
  breakout_up: "rompimento para cima",
  breakout_down: "rompimento para baixo",
  none: "nenhuma",
  unknown: "indefinido",
  favorable: "favorável",
  unfavorable: "desfavorável",
  mixed: "misto",
  elevated: "elevado",
  open: "aberta",
  closed: "fechada",
  closure: "feriado",
  weekend: "fim de semana",
  uncovered: "sem calendário",
};
const word = (value: string) => WORDS[value] ?? value.replaceAll("_", " ");

const FAMILIES: Record<string, string> = {
  trend: "Tendência",
  momentum: "Momento",
  volatility: "Volatilidade",
  levels: "Níveis",
  breakout: "Rompimento",
  divergence: "Divergência",
  market: "Mercado",
  macro: "Macro",
  chain: "On-chain",
  news: "Notícias",
};

const MACRO: Record<string, string> = {
  "policy-rate-effective": "Juro do Fed (efetivo)",
  "cpi-all-items": "Inflação ao consumidor (CPI)",
  "payroll-total-nonfarm": "Payroll (empregos)",
  "unemployment-rate": "Desemprego",
  "treasury-10y": "Título americano 10 anos",
  "treasury-2y": "Título americano 2 anos",
  "fed-balance-sheet": "Balanço do Fed",
  "us-m2": "Agregado M2",
  "usd-broad-index": "Índice amplo do dólar",
  "vix-close": "VIX",
  "sp500-close": "S&P 500",
  "nasdaq-composite-close": "Nasdaq",
  "wti-crude": "Petróleo WTI",
  "gold-london-pm": "Ouro (Londres)",
};

function Card(props: { title: string; error?: string; wide?: boolean; children?: ReactNode }) {
  return (
    <section className={props.wide ? "card wide" : "card"}>
      <h2>{props.title}</h2>
      {props.error && (
        <p className="warn">
          {props.error === "dataset_unavailable"
            ? "Sem dados: esta fonte não está configurada ou ainda não foi coletada."
            : `Indisponível (${props.error}).`}
        </p>
      )}
      {props.children}
    </section>
  );
}

type Evidence = {
  family: string;
  state: string;
  quality: string;
  measurements: { name: string; value: string; unit: string }[];
};
type Regimes = { timeframes: { timeframe: string; evidence: Evidence[] }[]; note: string };

function RegimeCard({ symbol }: { symbol: string }) {
  const { data, error } = useLoad<Regimes>(`/market/regimes/${symbol}`);
  const families = data?.timeframes[0]?.evidence.map((e) => e.family) ?? [];
  return (
    <Card title={`Regimes · ${symbol.replace("-", "/")}`} error={error} wide>
      {!data && !error && <p>Calculando…</p>}
      {data && (
        <table>
          <thead>
            <tr>
              <th />
              {data.timeframes.map((t) => (
                <th key={t.timeframe}>{t.timeframe}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {families.map((family, row) => (
              <tr key={family}>
                <th>{FAMILIES[family] ?? family}</th>
                {data.timeframes.map((t) => {
                  const e = t.evidence[row];
                  const detail = e?.measurements
                    .map((m) => `${m.name}: ${round(m.value, 4)} ${m.unit}`)
                    .join("\n");
                  return (
                    <td key={t.timeframe} title={detail}>
                      {!e ? "—" : e.quality === "valid" ? word(e.state) : word(e.quality)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="note">
        Descrição do passado recente com limiares de desenvolvimento. Não é previsão nem sinal.
      </p>
    </Card>
  );
}

type Context = {
  assessment: {
    reading: string;
    score: string | null;
    event_risk: string;
    as_of: string;
    families: { family: string; favorable: number; unfavorable: number; neutral: number }[];
    favorable: string[];
    unfavorable: string[];
    upcoming: string[];
  };
  absent: string[];
};

function ContextCard() {
  const { data, error } = useLoad<Context>("/context/BTC");
  const a = data?.assessment;
  return (
    <Card title="Contexto do Bitcoin" error={error}>
      {a && (
        <>
          <p>
            Leitura <strong>{word(a.reading)}</strong>
            {a.score !== null && ` (pontuação ${round(a.score)})`}; risco de evento{" "}
            <strong>{word(a.event_risk)}</strong>.
          </p>
          <table>
            <thead>
              <tr>
                <th>Família</th>
                <th>Favor.</th>
                <th>Desfav.</th>
                <th>Neutras</th>
              </tr>
            </thead>
            <tbody>
              {a.families.map((f) => (
                <tr key={f.family}>
                  <th>{FAMILIES[f.family] ?? f.family}</th>
                  <td className="up">{f.favorable}</td>
                  <td className="down">{f.unfavorable}</td>
                  <td>{f.neutral}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {a.upcoming.length > 0 && (
            <p>
              Próximos eventos:{" "}
              {a.upcoming
                .map((u) => {
                  const [name, at] = u.split("@");
                  return `${name.replace("release:", "divulgação ")}${at ? ` em ${day(at)}` : ""}`;
                })
                .join(", ")}
            </p>
          )}
          {data.absent.length > 0 && <p className="note">Ausente: {data.absent.join("; ")}</p>}
        </>
      )}
      <p className="note">
        Convenções de sinal declaradas e não validadas. Não é recomendação de compra ou venda.
      </p>
    </Card>
  );
}

type Calendar = {
  exchanges: {
    exchange: string;
    status: string;
    sessions: { open_at: string; close_at: string; early_close: boolean }[];
  }[];
  crypto_sessions: Record<string, string[]>;
};

function CalendarCard() {
  const { data, error } = useLoad<Calendar>("/calendar");
  return (
    <Card title="Calendário e sessões" error={error}>
      {data?.exchanges.map((x) => (
        <div key={x.exchange}>
          <h3>
            {x.exchange === "XNYS" ? "Bolsa de Nova York" : x.exchange === "XTKS" ? "Bolsa de Tóquio" : x.exchange}
            : {word(x.status)}
          </h3>
          <ul>
            {x.sessions.slice(0, 3).map((s) => (
              <li key={s.open_at}>
                {when(s.open_at)} até {when(s.close_at)}
                {s.early_close && " (fecha mais cedo)"}
              </li>
            ))}
          </ul>
        </div>
      ))}
      {data && (
        <p className="note">
          Sessões cripto ativas (convenção): {[...new Set(Object.values(data.crypto_sessions).flat())].join(", ") || "nenhuma"}.
          Horários no fuso deste computador.
        </p>
      )}
    </Card>
  );
}

type Reading = { period: string; value: string; unit: string };

function MacroRow({ id }: { id: string }) {
  const { data, error } = useLoad<{ items: Reading[] }>(`/macro/${id}?limit=2`, 600000);
  const last = data?.items[data.items.length - 1];
  const previous = data && data.items.length > 1 ? data.items[data.items.length - 2] : null;
  const change = last && previous ? Number(last.value) - Number(previous.value) : 0;
  return (
    <tr>
      <th>{MACRO[id] ?? id}</th>
      <td>{last ? round(last.value, 3) : error ? "indisponível" : data ? "sem dado" : "…"}</td>
      <td className={change > 0 ? "up" : change < 0 ? "down" : ""}>
        {last && previous ? `${change > 0 ? "+" : ""}${round(String(change), 3)}` : ""}
      </td>
      <td>{last?.unit}</td>
      <td>{last ? day(last.period) : ""}</td>
    </tr>
  );
}

function MacroCard() {
  const { data, error } = useLoad<{ macro: string[] }>("/catalog", 600000);
  return (
    <Card title="Macroeconomia" error={error} wide>
      <table>
        <thead>
          <tr>
            <th>Série</th>
            <th>Último</th>
            <th>Variação</th>
            <th>Unidade</th>
            <th>Período</th>
          </tr>
        </thead>
        <tbody>{data?.macro.map((id) => <MacroRow key={id} id={id} />)}</tbody>
      </table>
      <p className="note">Fonte: FRED/ALFRED, pelo que já foi coletado neste computador.</p>
    </Card>
  );
}

type Metrics = {
  tip_height: number;
  hashrate_estimate_hs: string;
  blocks_to_halving: number;
  interval_mean_seconds: string;
};

function ChainCard() {
  const { data, error } = useLoad<Metrics>("/onchain/metrics");
  return (
    <Card title="Rede Bitcoin" error={error}>
      {data && (
        <dl>
          <dt>Último bloco observado</dt>
          <dd>{data.tip_height}</dd>
          <dt>Hashrate estimado</dt>
          <dd>{round(String(Number(data.hashrate_estimate_hs) / 1e18), 0)} EH/s</dd>
          <dt>Intervalo médio entre blocos</dt>
          <dd>{round(data.interval_mean_seconds, 0)} s</dd>
          <dt>Blocos até o halving</dt>
          <dd>{data.blocks_to_halving}</dd>
        </dl>
      )}
      <p className="note">Observado em um único explorador, no momento da última coleta.</p>
    </Card>
  );
}

type News = {
  items: { item_id: string; title: string; url: string; attribution: string; published_at: string }[];
};

function NewsCard() {
  const { data, error } = useLoad<News>("/news?limit=30");
  const items = [...(data?.items ?? [])].sort((a, b) => b.published_at.localeCompare(a.published_at));
  return (
    <Card title="Notícias e comunicados" error={error} wide>
      <ul>
        {items.map((n) => (
          <li key={n.item_id}>
            <a
              href={n.url.startsWith("https://") ? n.url : undefined}
              target="_blank"
              rel="noreferrer noopener"
            >
              {n.title}
            </a>
            <small>
              {n.attribution} · {when(n.published_at)}
            </small>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function IntelligencePage({ symbol }: { symbol: string }) {
  return (
    <div className="page">
      <RegimeCard symbol={symbol} />
      <ContextCard />
      <ChainCard />
      <CalendarCard />
      <MacroCard />
      <NewsCard />
    </div>
  );
}

type Account = {
  account: string;
  label: string;
  halted: boolean;
  breaker: string;
  cash: string;
  peak_equity: string;
  positions: string[];
  ledger_entries: number;
  event_seq: number;
};
type Events = { events: { seq: number; kind: string; at: string }[]; tip: number };

function AccountCard({ name }: { name: string }) {
  const { data, error } = useLoad<Account>(`/paper/accounts/${name}`, 10000);
  const from = data ? Math.max(0, data.event_seq - 30) : null;
  const events = useLoad<Events>(
    from === null ? null : `/paper/accounts/${name}/events?cursor=${from}&limit=30`,
    10000,
  );
  return (
    <Card title={`Conta simulada · ${name}`} error={error} wide>
      {data && (
        <dl>
          <dt>Situação</dt>
          <dd>
            {data.label}
            {data.halted ? " · parada" : ""} · disjuntor {data.breaker}
          </dd>
          <dt>Caixa</dt>
          <dd>{round(data.cash)}</dd>
          <dt>Pico de patrimônio</dt>
          <dd>{round(data.peak_equity)}</dd>
          <dt>Posições</dt>
          <dd>{data.positions.join(", ") || "nenhuma"}</dd>
          <dt>Lançamentos</dt>
          <dd>{data.ledger_entries}</dd>
        </dl>
      )}
      <h3>Diário</h3>
      {events.error && (
        <p className="warn">
          Não foi possível ler o diário ({events.error}).
          {events.data ? " Abaixo está a última leitura que funcionou." : ""}
        </p>
      )}
      {!events.error && !events.data && <p>Lendo o diário…</p>}
      {!events.error && events.data?.events.length === 0 && <p>Esta conta ainda não tem eventos.</p>}
      <ul>
        {[...(events.data?.events ?? [])].reverse().map((e) => (
          <li key={e.seq}>
            {when(e.at)} · {e.kind}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function PaperPage() {
  const { data, error } = useLoad<string[]>("/paper/accounts", 30000);
  return (
    <div className="page">
      <Card title="Paper trading" error={error} wide>
        <p>Contas simuladas, nunca dinheiro real. O painel só lê; não cria nem altera ordens.</p>
        {error && (
          <p className="note">
            Para ver contas aqui, aponte <code>QUANTCORE_API_PAPER_DIR</code> no <code>.env</code> para
            a pasta das contas do paper trading e reinicie a API.
          </p>
        )}
        {data?.length === 0 && <p>Nenhuma conta na pasta configurada.</p>}
      </Card>
      {data?.map((name) => <AccountCard key={name} name={name} />)}
    </div>
  );
}

type Strategy = { name: string; version: string; family: string; description: string; maturity: string };
type Policy = { policy: Record<string, unknown> };
type Experiment = { model_id: string; version: string; status: string; at: string; reason: string };
type Dataset = { name: string; available: boolean; note: string };
type Process = { alerts: string[]; disk_free_bytes: number };

export function LabPage() {
  const strategies = useLoad<Strategy[]>("/strategies", 600000);
  const policy = useLoad<Policy>("/risk/policy", 600000);
  const experiments = useLoad<Experiment[]>("/experiments", 600000);
  const datasets = useLoad<Dataset[]>("/ready");
  const process = useLoad<Process>("/metrics", 30000);
  return (
    <div className="page">
      <Card title="Estratégias de referência" error={strategies.error} wide>
        <p className="warn">Nenhuma estratégia está aprovada. Nada aqui demonstra eficácia.</p>
        <table>
          <tbody>
            {strategies.data?.map((s) => (
              <tr key={s.name}>
                <th>{s.name}</th>
                <td>{s.family}</td>
                <td>{s.description}</td>
                <td>{s.maturity}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="Política de risco (só simulação)" error={policy.error}>
        <dl>
          {Object.entries(policy.data?.policy ?? {}).map(([key, value]) => (
            <span className="pair" key={key}>
              <dt>{key.replaceAll("_", " ")}</dt>
              <dd>{String(value)}</dd>
            </span>
          ))}
        </dl>
      </Card>
      <Card title="Experimentos e vereditos" error={experiments.error}>
        <ul>
          {experiments.data?.map((e, i) => (
            <li key={i}>
              {e.model_id} {e.version}: {e.status} — {e.reason}
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Dados disponíveis" error={datasets.error}>
        <table>
          <tbody>
            {datasets.data?.map((d) => (
              <tr key={d.name} title={d.note}>
                <th>{d.name}</th>
                <td className={d.available ? "up" : "warn"}>
                  {d.available ? "disponível" : "indisponível"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="note">
          Dados gravados no computador. O mercado ao vivo das outras telas fica só em memória.
        </p>
      </Card>
      <Card title="Sistema" error={process.error}>
        {process.data && (
          <>
            <p>Disco livre: {round(String(process.data.disk_free_bytes / 1e9), 0)} GB</p>
            <p className={process.data.alerts.length ? "warn" : "up"}>
              {process.data.alerts.join(", ") || "Sem alertas do processo."}
            </p>
          </>
        )}
      </Card>
    </div>
  );
}
