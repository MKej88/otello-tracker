import { useMemo, useState } from "react";
import LoadingPlaceholder from "./LoadingPlaceholder";
import ResourceNotice from "./ResourceNotice";
import { usePollingResource } from "./usePollingResource";
import { formatCompanyEventTitle, formatDate, formatDateTime } from "./uiFormat";
import { usePageUpdate } from "./pageUpdateStatus";
import "./news-events.css";

const REFRESH_MS = 5 * 60 * 1000;
const PAGE_SIZE = 10;
const CALENDAR_LIMIT = 8;

type CompanyFilter = "Alle" | "Otello" | "Bemobi";

type NewsItem = {
  id: number | string;
  company: "Otello" | "Bemobi";
  headline: string;
  published_at?: string | null;
  category?: string | null;
  category_label: string;
  summary?: string | null;
  source?: string | null;
  url?: string | null;
  original_url?: string | null;
  translation_status?: "PENDING" | "PROCESSING" | "READY" | "FAILED" | "NOT_REQUIRED" | "UNQUEUED" | null;
  translated_pdf_url?: string | null;
};

type EventItem = {
  id: string;
  date: string;
  starts_at_utc?: string | null;
  time_status?: string;
  company: "Otello" | "Bemobi";
  title: string;
  date_label: string;
  confirmed: boolean;
  source?: string | null;
  url?: string | null;
};

type Payload = {
  ready: boolean;
  freshness?: { checked_at?: string | null; warning?: string | null };
  news?: NewsItem[];
  events?: EventItem[];
};

function dateLabel(input?: string | null, includeTime = false) {
  if (!input) return "Dato mangler";
  return includeTime ? formatDateTime(input) : formatDate(input);
}

function SourceLink({ url, source }: { url?: string | null; source?: string | null }) {
  const label = source ?? "Originalkilde";
  if (!url) return <span className="newsSource">{label}</span>;
  return (
    <a className="newsSourceLink" href={url} target="_blank" rel="noreferrer">
      {label} <span aria-hidden="true">↗</span>
    </a>
  );
}

function NewsSourceMeta({ item }: { item: NewsItem }) {
  return (
    <span className="newsSourceMeta">
      {item.translated_pdf_url && <><a className="newsSourceLink" href={item.translated_pdf_url} target="_blank" rel="noreferrer">Les norsk oversettelse ↗</a>{" · "}</>}
      {item.translation_status === "PROCESSING" || item.translation_status === "PENDING" ? <span>Norsk oversettelse behandles … · </span> : null}
      {item.translation_status === "FAILED" ? <span>Norsk oversettelse er foreløpig ikke tilgjengelig. · </span> : null}
      {item.company === "Bemobi" && (item.translation_status === "UNQUEUED" || item.translation_status == null) ? <span>Avventer norsk oversettelse · </span> : null}
      {item.company === "Bemobi" && item.translation_status === "NOT_REQUIRED" && !item.translated_pdf_url ? <span>Norsk PDF ikke tilgjengelig · </span> : null}
      Offisiell · <SourceLink source="Original PDF" url={item.original_url ?? item.url} />
    </span>
  );
}

function categoryLabel(item: NewsItem) {
  return item.category === "JCP" ? "Renter på egenkapital" : item.category_label;
}

export default function NewsEventsPage() {
  const { data, refreshFailed } = usePollingResource<Payload>(
    "/api/news-events",
    REFRESH_MS,
    true,
  );
  const [company, setCompany] = useState<CompanyFilter>("Alle");
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);
  usePageUpdate(data?.freshness?.checked_at, "daily", {
    label: "Sist kontrollert",
    warning: refreshFailed
      ? (data ? "Ny kontroll feilet – viser siste tilgjengelige data." : "Kontrollen feilet.")
      : data?.freshness?.warning,
  });

  const filteredNews = useMemo(() => (data?.news ?? []).filter((item) => (
    company === "Alle" || item.company === company
  )), [company, data?.news]);

  const regularNews = filteredNews;
  const visibleNews = regularNews.slice(0, visibleCount);

  const events = useMemo(() => (data?.events ?? []).filter(
    (item) => company === "Alle" || item.company === company,
  ), [company, data?.events]);
  if (refreshFailed && !data) {
    return <ResourceNotice kind="error">Kunne ikke hente nyheter og hendelser. Vi prøver igjen automatisk.</ResourceNotice>;
  }

  const calendarEvents = events.slice(0, CALENDAR_LIMIT);

  const nextEvent = events[0] ?? null;

  function changeCompany(next: CompanyFilter) {
    setCompany(next);
    setVisibleCount(PAGE_SIZE);
  }

  return (
    <div className="investorPage newsEventsPage">
      <section className="card newsHero newsHeroClean">
        <div>
          <span className="label">NYHETER</span>
          <h2>Siste relevante hendelser for Otello og Bemobi</h2>
          <p>Kun offisielle meldinger fra NewsWeb, CVM og Bemobis hjemmeside, med originalkilden ett klikk unna.</p>
          {refreshFailed && <small className="newsStaleNote">Ny oppdatering feilet · viser siste gode data</small>}
        </div>
        <div className="newsNextEvent">
          <span className="label">NESTE DATO</span>
          {nextEvent ? (
            <>
              <strong>{formatDate(nextEvent.date)}</strong>
              {nextEvent.starts_at_utc ? <small>{formatDateTime(nextEvent.starts_at_utc)} (norsk tid)</small> : nextEvent.time_status === "NOT_PUBLISHED" ? <small>Tidspunkt ikke publisert</small> : null}
              <span>{formatCompanyEventTitle(nextEvent.title, nextEvent.company)}</span>
              <small>{nextEvent.company} · {nextEvent.confirmed ? "Bekreftet" : "Forventet"}</small>
            </>
          ) : (
            <span className="newsNextEventEmpty">Ingen kjent dato</span>
          )}
        </div>
      </section>

      <section className="newsToolbar" aria-label="Filtrer innhold">
        <div className="newsFilterGroup">
          <span className="newsFilterLabel">Selskap</span>
          <div className="newsFilterButtons">
            {(["Alle", "Otello", "Bemobi"] as CompanyFilter[]).map((item) => (
              <button
                className={company === item ? "periodButton active" : "periodButton"}
                key={item}
                onClick={() => changeCompany(item)}
                type="button"
              >
                {item}
              </button>
            ))}
          </div>
        </div>
      </section>

      <section className="newsLayout">
        <div className="newsColumn" id="latest-filings">
          <div className="sectionHeading">
            <div>
              <span className="label">SISTE MELDINGER</span>
              <h2>Meldinger og nyheter</h2>
            </div>
            {regularNews.length > 0 && <span className="pill">{Math.min(visibleCount, regularNews.length)} AV {regularNews.length}</span>}
          </div>

          {!data && <LoadingPlaceholder className="loadingPlaceholderNews" label="Laster meldinger og nyheter" />}
          {data && filteredNews.length === 0 && <article className="card emptyNewsCard">Ingen meldinger funnet for dette filteret.</article>}
          <div className="newsList newsListCompact">
            {visibleNews.map((item) => {
              return (
                <article className="card newsCard newsCardCompact" key={item.id}>
                  <div className="newsCardTop">
                    <div className="newsMeta newsMetaCompact">
                      <span className="companyTag" data-event-scope={item.company.toLowerCase()}>{item.company}</span>
                      <span>{categoryLabel(item)}</span>
                    </div>
                  </div>
                  <h3>{item.headline}</h3>
                  {item.summary ? <><strong className="newsSummaryLabel">Kort fortalt</strong><p>{item.summary.replace(/^Kort fortalt:\s*/i, "")}</p></> : item.company === "Bemobi" ? <p>Norsk innholdssammendrag er ikke ferdig. Se originaldokumentet.</p> : null}
                  <div className="newsCardFooter newsCardFooterCompact">
                    <time dateTime={item.published_at ?? undefined}>{dateLabel(item.published_at, true)}</time>
                    <NewsSourceMeta item={item} />
                  </div>
                </article>
              );
            })}
          </div>

          {visibleCount < regularNews.length && (
            <div className="newsLoadMoreWrap">
              <button className="periodButton newsLoadMore" type="button" onClick={() => setVisibleCount((count) => count + PAGE_SIZE)}>
                Vis flere
              </button>
            </div>
          )}
        </div>

        <aside className="calendarColumn">
          <div className="sectionHeading">
            <div>
              <span className="label">FREMOVER</span>
              <h2>Kommende</h2>
            </div>
          </div>
          <div className="card calendarCard calendarCardCompact">
            {!data && <LoadingPlaceholder className="loadingPlaceholderCalendar" label="Laster kommende kalenderhendelser" />}
            {data && events.length === 0 && <p className="emptyCalendar">Ingen kjente kommende datoer for dette filteret.</p>}
            {calendarEvents.map((item) => (
              <div className={`calendarEvent calendarEventCompact calendarEvent${item.company}`} key={item.id}>
                <time dateTime={item.date}><strong>{formatDate(item.date)}</strong></time>
                <div>
                  <div className="newsMeta newsMetaCompact">
                    <span className="companyTag" data-event-scope={item.company.toLowerCase()}>{item.company}</span>
                  </div>
                  <h3>{formatCompanyEventTitle(item.title, item.company)}</h3>
                  {item.starts_at_utc ? <p>{formatDateTime(item.starts_at_utc)} (norsk tid)</p> : item.time_status === "NOT_PUBLISHED" ? <p>Tidspunkt ikke publisert</p> : null}
                  <p>{item.date_label} · {item.confirmed ? "Bekreftet" : "Forventet"}</p>
                  <SourceLink source={item.source} url={item.url} />
                </div>
              </div>
            ))}
            {events.length > CALENDAR_LIMIT && (
              <p className="calendarMore">+ {events.length - CALENDAR_LIMIT} flere kommende datoer</p>
            )}
          </div>
          <p className="calendarNote">Forventede datoer kan endres. Originalkilden er fasiten.</p>
        </aside>
      </section>
    </div>
  );
}
