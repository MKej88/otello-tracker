import norwayFlag from "./assets/flags/norway.png";
import brazilFlag from "./assets/flags/brazil.png";
import { cachedDateTimeFormatter } from "./uiFormat";
import { usePollingResource } from "./usePollingResource";

const MARKETS = [
  { key: "oslo", flag: norwayFlag, label: "Oslo Børs (OTEC)" },
  { key: "b3", flag: brazilFlag, label: "B3 (BMOB3)" },
  { key: "fx", label: "Valutamarkedet (BRL/NOK)" },
] as const;

type MarketStatus = {
  state: "open" | "closed" | "closed_today" | "before_open" | "limited";
  next_open_at?: string;
  closes_at?: string;
  shortened?: boolean;
  quote_state?: "delayed" | "error" | "market_closed" | null;
};

type Payload = Record<typeof MARKETS[number]["key"], MarketStatus>;

const timeFormatter = cachedDateTimeFormatter("nb-NO", {
  hour: "2-digit", minute: "2-digit", timeZone: "Europe/Oslo", hourCycle: "h23",
});
const dayFormatter = cachedDateTimeFormatter("nb-NO", {
  weekday: "short", day: "numeric", month: "short", timeZone: "Europe/Oslo",
});

function statusDetails(market: MarketStatus) {
  const nextOpen = market.next_open_at ? new Date(market.next_open_at) : null;
  const labels = {
    open: "Åpen",
    closed: "Stengt",
    closed_today: "Stengt i dag",
    before_open: nextOpen ? `Åpner kl.\u00a0${timeFormatter.format(nextOpen)}` : "Stengt",
    limited: "Begrenset handel",
  };
  const details = [];
  if (market.shortened) {
    details.push("Forkortet handelsdag");
    if (market.state === "open" && market.closes_at) {
      details.push(`Stenger kl.\u00a0${timeFormatter.format(new Date(market.closes_at))}`);
    }
  }
  if (market.state === "closed" || market.state === "closed_today") {
    details.push(nextOpen
      ? `Åpner ${dayFormatter.format(nextOpen)} kl.\u00a0${timeFormatter.format(nextOpen)}`
      : "Neste åpning ikke oppgitt");
  }
  if (market.quote_state === "error") details.push("Feil ved kursinnhenting");
  if (market.quote_state === "delayed") details.push("Forsinkede kursdata");
  return { label: labels[market.state], details };
}

export default function OverviewMarketStatus({ refreshMs }: { refreshMs: number }) {
  const { data, refreshFailed } = usePollingResource<Payload>("/api/market/status", refreshMs, true);
  return (
    <dl className="overviewMarketStatus" aria-label="Markedsstatus i norsk tid" aria-live="polite">
      {MARKETS.map(({ key, label, ...market }) => {
        const status = refreshFailed ? undefined : data?.[key];
        const text = status ? statusDetails(status) : null;
        return (
          <div key={key}>
            <dt>{"flag" in market && <img className="overviewMarketFlag" src={market.flag} width={16} height={11} alt="" />}{label}</dt>
            <dd>
              <b className="overviewMarketState" data-state={status?.state}>
                {text?.label ?? (refreshFailed || data ? "Status utilgjengelig" : "Laster status …")}
              </b>
              {text?.details.length ? <span className="overviewMarketDetails">{text.details.join(" · ")}</span> : null}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}
