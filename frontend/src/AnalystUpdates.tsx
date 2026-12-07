import type { NextQuarterEstimate } from "./nextQuarterConsensus";
import type { ConsensusHistoryLink } from "./ConsensusHistoryPanel";

type Analyst = { institution: string; target_price_brl: number; last_update: string; rating: string };
type Item = { key: string; date: string; title: string; detail: string; url?: string | null };
const validDate = (date?: string | null): date is string => !!date && /^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(Date.parse(date));
const format = (number: number) => number.toLocaleString("nb-NO", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export default function AnalystUpdates({ analysts, coverageUrl, estimates, history }: {
  analysts: Analyst[]; coverageUrl?: string | null; estimates: NextQuarterEstimate[]; history?: ConsensusHistoryLink;
}) {
  const items = new Map<string, Item>();
  for (const analyst of analysts) {
    if (!validDate(analyst.last_update) || !Number.isFinite(analyst.target_price_brl) || analyst.target_price_brl <= 0) continue;
    const key = "target:" + analyst.institution + ":" + analyst.last_update;
    items.set(key, { key, date: analyst.last_update, title: analyst.institution, detail: "Registrert kursmål R$ " + format(analyst.target_price_brl) + " (ikke nødvendigvis en revisjon)", url: coverageUrl });
  }
  for (const estimate of estimates) {
    if (!validDate(estimate.published_date) || !estimate.broker || !estimate.source_url) continue;
    const key = "preview:" + estimate.broker + ":" + estimate.published_date + ":" + estimate.source_url;
    items.set(key, { key, date: estimate.published_date, title: estimate.broker, detail: "Offentlig kvartalsestimat", url: estimate.source_url });
  }
  for (const event of history?.events ?? []) {
    const r = event.model_revision;
    if (r?.status !== "PUBLIC_UPDATE" || !validDate(r.after_date) || !r.broker || !r.source_url) continue;
    const key = "revision:" + r.broker + ":" + r.after_date + ":" + r.source_url;
    const before = r.target_before_brl, after = r.target_after_brl;
    const detail = typeof before === "number" && Number.isFinite(before) && typeof after === "number" && Number.isFinite(after)
      ? "Kursmål R$ " + format(before) + " → R$ " + format(after)
      : "Dokumentert modelloppdatering etter " + event.period;
    items.set(key, { key, date: r.after_date, title: r.broker, detail, url: r.source_url });
  }
  const rows = [...items.values()].sort((a,b) => b.date.localeCompare(a.date) || a.title.localeCompare(b.title, "nb-NO")).slice(0, 8);
  return <section className="card cardStandard consensusAnalystUpdates">
    <div className="cardHeader"><div><span className="label">ANALYTIKEROPPDATERINGER</span><h2>Siste dokumenterte analyser og kursmål</h2></div></div>
    {rows.length ? <div className="consensusUpdateList">{rows.map(item => <article key={item.key}>
      <time dateTime={item.date}>{item.date.split("-").reverse().join(".")}</time>
      <div><strong>{item.title}</strong><span>{item.detail}</span></div>
      {item.url && <a href={item.url} target="_blank" rel="noreferrer">Kilde →</a>}
    </article>)}</div> : <p className="consensusEmptyInline">Ingen daterte analytikeroppdateringer tilgjengelig.</p>}
    <p className="consensusNote">Viser dokumenterte datoer fra eksisterende kilder, ikke en komplett researchfeed. Bare sammenlignbare før- og etterverdier omtales som endring.</p>
  </section>;
}
