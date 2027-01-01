import { useEffect, useState } from "react";
import { formatNumber as n, formatDate, formatInteger } from "./uiFormat";
import { allocate, netDividend } from "./cashScenarios";

type Value = number | null | undefined;

function Toggle({ options, value, change }: {
  options: string[]; value: string; change: (option: string) => void;
}) {
  return <div className="cashToggle">{options.map(option =>
    <button type="button" key={option} aria-pressed={option === value}
      onClick={() => change(option)}>{option}</button>)}</div>;
}

export function Simulator({ cash, shares, nav, price }: {
  cash: Value; shares: Value; nav: Value; price: Value;
}) {
  const [budget, setBudget] = useState(0);
  const [reserve, setReserve] = useState(0);
  const [dividend, setDividend] = useState(0);
  const [quote, setQuote] = useState<number>();
  const buyPrice = quote ?? price;
  if (cash == null || cash < 0 || !shares || !nav || !buyPrice) return null;
  const result = allocate(cash, shares, nav, buyPrice, reserve, budget, dividend);
  function slider(label: string, value: number, set: (v: number) => void, isPrice = false) {
    return <label className="cashControl">{label}
      <strong>{n(value, isPrice ? 2 : 1)} {isPrice ? "kr" : "mill. kr"}</strong>
      <input type="range" min={isPrice ? 0.01 : 0} step={isPrice ? 0.01 : 0.1}
        max={isPrice ? Math.ceil(Math.max(nav!, price ?? 0) * 2) : Math.floor(cash! * 10) / 10}
        value={value} onChange={event => set(event.target.valueAsNumber)} />
    </label>;
  }
  return <article className="card cardStandard cashAnalysis">
    <div className="cardHeader"><h2>Kapitalallokering</h2><span className="pill">Scenario</span></div>
    <p className="cashNote">Hypotetisk tilbakekjøp før utbytte, uavhengig av mandat. Reserven blir stående på konto.</p>
    {slider("Tilbakekjøp", budget, setBudget)}
    {slider("Kjøpskurs", buyPrice, setQuote, true)}
    {slider("Utbytte", dividend, setDividend)}
    {slider("Minste reserve", reserve, setReserve)}
    {result ? <div className="cashBridgeRows">
      <div>Aksjer kjøpt<strong>{formatInteger(result.bought)}</strong></div>
      <div>Gjenværende kontanter<strong>{n(result.balance, 1)} mill. kr</strong></div>
      <div>Utbytte per aksje<strong>{n(result.payout)} kr</strong></div>
      <div>NAV etter utbytte<strong>{n(result.navAfter)} kr</strong></div>
      <div>Endring i NAV per aksje<strong>{n(result.navAfter - nav)} kr</strong></div>
    </div> : <p role="alert">Reduser beløpene slik at kontantene dekker både utbetalinger og reserve.</p>}
    <button className="cashReset" onClick={() => {
      setBudget(0); setDividend(0); setReserve(0); setQuote(undefined);
    }}>Nullstill</button>
  </article>;
}

export function Matrix({ result, share, tax, fx, shares }: {
  result: Value; share: Value; tax: Value; fx: Value; shares: Value;
}) {
  const [unit, setUnit] = useState("Mill. kr");
  const perShare = unit === "Per aksje";
  const rates = [1.5, 1.6, 1.7, 1.8, 1.9, 2];
  const current = fx && fx > 0 ? fx : null;
  if (current) {
    const index = rates.findIndex(rate => n(rate, 3) === n(current, 3));
    if (index < 0) rates.push(current);
    else rates[index] = current;
  }
  return <section className="card cardStandard cashAnalysis">
    <div className="cardHeader"><h2>Utbytte fra Bemobi ved ulike valutakurser</h2>
      <Toggle options={["Mill. kr", "Per aksje"]} value={unit} change={setUnit} /></div>
    {result == null || share == null || tax == null || netDividend(result, share, tax, 1, 100) == null
      || (perShare && (!shares || shares <= 0)) ? <p>Mangler grunnlag for beregning.</p> : <>
      <p className="cashNote">Netto til Otello ved ulik utdelingsgrad. Resultat siste 12 måneder R$ {n(result, 1)} mill. · Distribusjonsandel {n(share)} % · Kildeskatt {n(tax, 1)} %</p>
      <table><thead><tr><th>BRL/NOK</th><th>50 %</th><th>75 %</th><th>100 %</th></tr></thead>
        <tbody>{rates.sort((a,b) => a-b).map(rate =>
          <tr key={rate} className={current === rate ? "cashCurrent" : ""}>
            <th scope="row">{n(rate, 3)}{current === rate && " •"}</th>
            {[50, 75, 100].map(payout => {
              const value = netDividend(result, share, tax, rate, payout)!;
              return <td key={payout} style={{backgroundColor: `rgb(44 152 255 / ${rate / Math.max(...rates) * payout * 0.36}%)`}}>
                {n(perShare ? value * 1e6 / shares! : value, perShare ? 2 : 1)}</td>;
            })}
          </tr>)}</tbody></table>
      <small>{current && "• Modellens valutakurs. "}Scenario for ordinært utbytte, ikke en prognose.</small>
    </>}
  </section>;
}

type Report = { as_of_date: string; amount_nok: string | null; shares: number | null };

export function CashHistory({ date, report, estimate, perStock }: {
  date?: string | null; report?: string | null; estimate: Value; perStock: Value;
}) {
  const [rows, setRows] = useState<Report[] | null>();
  const [period, setPeriod] = useState("3 år");
  const [unit, setUnit] = useState("Mill. kr");
  useEffect(() => {
    const controller = new AbortController();
    setRows(undefined);
    fetch("/api/dashboard/cash-history", { signal: controller.signal })
      .then(response => response.ok ? response.json() : null)
      .then(data => setRows(Array.isArray(data?.points) ? data.points : null))
      .catch(() => { if (!controller.signal.aborted) setRows(null); });
    return () => controller.abort();
  }, [report]);
  const perShare = unit === "Per aksje";
  const end = Date.parse(date ?? "");
  const start = period === "Maks" ? -Infinity : end - parseInt(period) * 365.25 * 86400000;
  const points = (rows ?? []).flatMap(row => {
    const time = Date.parse(row.as_of_date);
    if (!(time >= start && time <= end) || !String(row.amount_nok ?? "").trim()
        || (perShare && !(Number(row.shares) > 0))) return [];
    const value = Number(row.amount_nok) / (perShare ? Number(row.shares) : 1e6);
    return Number.isFinite(value) ? [{ time, value, date: row.as_of_date, estimated: false }] : [];
  });
  const value = perShare ? perStock : estimate;
  const latest = points.at(-1);
  if (latest && latest.date === report && latest.time < end && date && value != null && Number.isFinite(value)) {
    points.push({ time: end, date, value, estimated: true });
  }
  const min = Math.min(0, ...points.map(p => p.value));
  const max = Math.max(1, ...points.map(p => p.value));
  const coords = points.map(p => ({
    ...p, x: 64 + 624 * (p.time - points[0].time) / Math.max(1, end - points[0].time),
    y: 180 - 156 * (p.value - min) / (max - min),
  }));
  const ticks = coords.filter((p, i) => i === 0 || i === coords.length - 1 ||
    (p.x < 600 && Math.floor((p.x - 64) / 110) > Math.floor((coords[i-1].x - 64) / 110)));
  const digits = perShare ? 2 : 1;
  return <section className="card cardStandard cashAnalysis">
    <div className="cardHeader"><h2>Historisk kontantbeholdning</h2>
      <Toggle options={["1 år", "3 år", "5 år", "Maks"]} value={period} change={setPeriod}/>
      <Toggle options={["Mill. kr", "Per aksje"]} value={unit} change={setUnit}/>
    </div>
    {rows === null ? <p role="status">Historikken kunne ikke hentes.</p> : !rows ? <p>Laster historikk …</p> : !points.length ? <p>Ingen tilgjengelige rapporttall for perioden.</p> : <>
      <div className="cashPlot">
        <svg viewBox="0 0 730 215" role="img" aria-label="Kontantbeholdning over tid. Alle verdiene står i tabellen under.">
          {[0,1,2,3,4].map(i => <g key={i}>
            <path d={`M64 ${180-i*39}h624`} stroke="currentColor" opacity=".18"/>
            <text x="56" y={184-i*39} textAnchor="end">{n(min+(max-min)*i/4, digits)}</text>
          </g>)}
          {coords.map((p,i) => <g key={p.date}>
            {i > 0 && <line x1={coords[i-1].x} y1={coords[i-1].y} x2={p.x} y2={p.y}
              stroke="#51acff" strokeWidth="2.5" strokeDasharray={p.estimated ? "5 5" : undefined}/>}
            <circle cx={p.x} cy={p.y} r="4" fill={p.estimated ? "#efba60" : "#51acff"}>
              <title>{formatDate(p.date)} · {n(p.value,digits)}</title>
            </circle>
            {ticks.includes(p) &&
              <text x={p.x} y="204" textAnchor="middle">{formatDate(p.date)}</text>}
          </g>)}
        </svg>
      </div>
      <details><summary>Rapporterte tall{points.at(-1)?.estimated && " og stiplet estimat"} · {unit}</summary>
        <table><tbody>{points.map(p => <tr key={p.date}>
          <th>{formatDate(p.date)}</th><td>{p.estimated ? "Estimat" : "Rapportert"}</td>
          <td>{n(p.value,digits)}</td></tr>)}</tbody></table>
      </details>
    </>}
  </section>;
}

export function Waterfall({ start, end, movements }: {
  start: Value; end: Value; movements?: {label: string; amount_mnok?: Value}[];
}) {
  if (start == null || end == null || !movements?.length || movements.some(m => m.amount_mnok == null)) return null;
  let total = start;
  const bars = [{label: "Rapportert", from: 0, to: start}, ...movements.map(m => {
    const from = total;
    total += m.amount_mnok!;
    return {label: m.label, from, to: total};
  }), {label: "Estimat", from: 0, to: end}];
  if (Math.abs(total - end) > 0.01) return null;
  const low = Math.min(0, ...bars.map(b => b.to));
  const range = Math.max(...bars.map(b => b.to)) - low || 1;
  return <div className="cashFalls" aria-hidden="true">{bars.map(({from,to,label},i) =>
    <div key={i} title={label}>
      <b style={{ bottom: (Math.min(from,to)-low)/range*100+"%", height: Math.abs(to-from)/range*100+"%",
        background: i === 0 || i === bars.length-1 ? "#51acff" : to < from ? "#ff8989" : "#68dda9" }}>
        <span>{n(to-from,1)}</span>
      </b>
      <small>{label}</small>
    </div>)}</div>;
}
