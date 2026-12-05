import { buildNavBridge, finite, visualDomain, waterfallDomain, type DiscountStatistics, type VisualItem } from "./navVisualModel";
import { percentileAssessment } from "./percentileAssessment";
import { formatNumber, formatDate } from "./uiFormat";

const fmt = (n?: number | null, digits = 2) => finite(n) ? formatNumber(n, digits) : "–";
const kr = (n?: number | null) => finite(n) ? `${fmt(n)} kr` : "–";
const signedKr = (n: number) => `${n >= 0.005 ? "+" : n <= -0.005 ? "−" : ""}${fmt(Math.abs(n))} kr`;
const percent = (n?: number | null) => finite(n) ? `${fmt(n, 1)} %` : "–";

function RangeBar({ from, to, low, high, tone }: { from: number; to: number; low: number; high: number; tone: string }) {
  const x = (n: number) => (n - low) / (high - low) * 100;
  return <svg className="navVisualBar" viewBox="0 0 100 12" preserveAspectRatio="none" aria-hidden="true">
    <rect className="navVisualTrack" x="0" y="0" width="100" height="12" />
    <line className="navVisualZero" x1={x(0)} x2={x(0)} y1="0" y2="12" />
    <rect className={`navVisualFill ${tone}`} x={Math.min(x(from), x(to))} y="2" width={Math.abs(x(to) - x(from))} height="8" />
    {from === to && <line className="navVisualZero" x1={x(to)} x2={x(to)} y1="2" y2="10" />}
  </svg>;
}

export function NavCompositionChart({ items, total }: { items: VisualItem[]; total?: number | null }) {
  const { low, high } = visualDomain(items.flatMap((item) => finite(item.amount) ? [item.amount] : []));
  return <div className="navVisualBlock" aria-label="NAV-sammensetning i kroner per aksje">
    <p className="navVisualCaption">Verdi per aksje · felles skala med nullpunkt</p>
    {items.map((item) => <div className="navVisualRow" key={item.key}>
      <span>{item.label}</span>
      {finite(item.amount) ? <RangeBar from={0} to={item.amount} low={low} high={high} tone={item.amount < 0 ? "loss" : "asset"} /> : <span className="navVisualMissing">Mangler data</span>}
      <strong className={`numeric ${finite(item.amount) && item.amount < 0 ? "negative" : ""}`}>{kr(item.amount)}</strong>
    </div>)}
    <div className="navVisualRow navVisualTotal"><strong>Totalt NAV</strong><span /><strong className="numeric">{kr(total)}</strong></div>
  </div>;
}

function waterfallLabel(label: string) {
  const shortLabels: Record<string, string> = {
    "NAV ved start": "Start",
    "NAV ved slutt": "Slutt",
    "Bemobi – netto": "Bemobi",
    "Bemobi-utbetalinger": "Utbetalinger",
    "Tilbakekjøp – netto": "Tilbakekjøp",
    "Patentoppgjør": "Patent",
    "Øvrige nettoeiendeler": "Øvrige",
    "Opsjoner – estimert kontantoppgjør": "Opsjoner",
    "Øvrig kontantendring": "Kontanter",
    "Avstemmingsdifferanse": "Avstemming",
  };
  return shortLabels[label] ?? label;
}

export function NavWaterfallChart({ start, end, drivers }: { start?: number | null; end?: number | null; drivers: VisualItem[] }) {
  const bars = buildNavBridge(start, end, drivers);
  if (!bars) return <p className="dataNotice">Fossediagrammet krever komplett NAV og tilgjengelige verdidrivere.</p>;
  const { low, high, ticks, baseline } = waterfallDomain(bars);
  const width = Math.max(640, bars.length * 76 + 64);
  const height = 320, left = 52, right = 16, top = 25, bottom = 74;
  const plotBottom = height - bottom;
  const slot = (width - left - right) / bars.length;
  const barWidth = Math.min(43, slot * 0.58);
  const center = (i: number) => left + (i + 0.5) * slot;
  const y = (n: number) => top + (high - n) / (high - low) * (plotBottom - top);
  return <div className="navVisualBlock navWaterfallCard">
    <p className="navVisualCaption">Fossediagram · kr per aksje · hver endring bygger på forrige nivå</p>
    <div className="navWaterfallScroll" tabIndex={0} role="region" aria-label="Fossediagram, kan rulles sidelengs">
      <svg className="navWaterfallSvg" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
        aria-label={`NAV fra ${kr(start)} til ${kr(end)}. ${bars.filter(b => !b.total).map(b => b.label + ": " + signedKr(b.amount)).join("; ")}`}>
        {ticks.map(tick => <g key={tick}>
          <line className="navWaterfallGrid" x1={left} x2={width - right} y1={y(tick)} y2={y(tick)} />
          <text className="navWaterfallAxis" x={left - 8} y={y(tick) + 4} textAnchor="end">{fmt(tick, high - low >= 10 ? 1 : 2)}</text>
        </g>)}
        {bars.map((bar, i) => {
          const from = bar.total ? baseline : bar.from;
          const to = bar.to;
          const yTop = Math.min(y(from), y(to));
          const barHeight = Math.abs(y(from) - y(to));
          const tone = bar.total ? "asset" : bar.amount < 0 ? "loss" : "gain";
          const cx = center(i);
          const label = waterfallLabel(bar.label);
          return <g key={bar.key}>
            <title>{bar.label}: {bar.total ? kr(bar.amount) : signedKr(bar.amount)}</title>
            {i > 0 && <line className="navWaterfallConnector"
              x1={center(i - 1) + barWidth / 2} x2={cx - barWidth / 2}
              y1={y(bars[i - 1].to)} y2={y(bars[i - 1].to)} />}
            {barHeight >= 1 ? <rect className={`navVisualFill ${tone}`} x={cx - barWidth / 2} y={yTop} width={barWidth} height={barHeight} rx="2" />
              : <line className={`navWaterfallTiny ${tone}`} x1={cx - barWidth / 2} x2={cx + barWidth / 2} y1={y(to)} y2={y(to)} />}
            <text className={`navWaterfallValue ${tone}`} x={cx} y={yTop - 7} textAnchor="middle">{bar.total ? fmt(bar.amount) : signedKr(bar.amount).replace(" kr", "")}</text>
            <text className="navWaterfallLabel" x={cx + 4} y={plotBottom + 13}
              transform={`rotate(-32 ${cx + 4} ${plotBottom + 13})`} textAnchor="end">{label.length > 20 ? label.slice(0, 18) + "…" : label}</text>
          </g>;
        })}
      </svg>
    </div>
    <p className="navVisualCaption">{baseline !== 0 ? "Avkortet Y-akse. " : ""}Blå: total NAV · grønn: positivt bidrag · rød: negativt bidrag. Fullstendige verdier og forklaringer i tabellen nedenfor.</p>
  </div>;
}

export function NavDiscountContext({ stats, from, to, count, liveDiscount, failed }: {
  stats?: DiscountStatistics; from?: string; to?: string; count?: number; liveDiscount?: number | null; failed: boolean;
}) {
  const percentile = stats?.current_percentile;
  const validPercentile = finite(percentile) && percentile >= 0 && percentile <= 100;
  const assessment = percentileAssessment(percentile, "siste 12 måneder");
  const p10 = stats?.p10_discount_pct, p90 = stats?.p90_discount_pct, median = stats?.median_discount_pct;
  const historical = stats?.current_discount_pct;
  const rangeReady = finite(p10) && finite(p90) && finite(median) && p10 <= median && median <= p90;
  const values = [p10, p90, median, liveDiscount].filter(finite);
  const lo = values.length ? Math.min(...values) : 0, hi = values.length ? Math.max(...values) : 1;
  const pad = Math.max((hi - lo) * 0.08, 0.5);
  const x = (n: number) => 4 + (n - lo + pad) / (hi - lo + 2 * pad) * 92;
  return <section className="card navDiscountContext">
    <div className="cardHeader"><div><span className="label">VERDSETTELSE</span><h2>Historisk NAV-rabatt · 12 måneder</h2></div></div>
    {!stats ? <p className="dataNotice">{failed ? "Kunne ikke hente historisk verdsettelse." : "Venter på historiske NAV-observasjoner."}</p> : <>
      <div className="navDiscountKpis">
        <div><span>10. persentil</span><strong className="numeric">{percent(p10)}</strong></div>
        <div><span>Median</span><strong className="numeric">{percent(median)}</strong></div>
        <div><span>90. persentil</span><strong className="numeric">{percent(p90)}</strong></div>
        <div><span>Siste historiske plassering</span><strong className="numeric">{validPercentile ? `${fmt(percentile, 0)}. persentil` : "–"}</strong></div>
      </div>
      {rangeReady && <div className="navDiscountRange">
        <svg viewBox="0 0 100 16" preserveAspectRatio="none" aria-hidden="true">
          <rect className="navVisualTrack" x="4" y="5" width="92" height="6" rx="1" />
          <rect className="navDiscountBand" x={x(p10)} y="5" width={x(p90) - x(p10)} height="6" />
          <line className="navDiscountMedian" x1={x(median)} x2={x(median)} y1="2" y2="14" />
          {finite(liveDiscount) && <line className="navDiscountCurrent" x1={x(liveDiscount)} x2={x(liveDiscount)} y1="1" y2="15" />}
        </svg>
        <div className="navDiscountLegend"><span>10.–90. persentil: {percent(p10)} – {percent(p90)}</span><span>Stiplet: median</span><span>Heltrukket: vist rabatt {percent(liveDiscount)}</span></div>
      </div>}
      {validPercentile && <p className="methodNote">{assessment.label}. {assessment.explanation} Historisk rabatt: {percent(historical)}. Persentilen gjelder siste historiske observasjon, ikke nødvendigvis intradag.</p>}
      <p className="methodNote">{formatDate(from)} – {formatDate(to)} · {finite(count ?? stats.count) ? (count ?? stats.count)!.toLocaleString("nb-NO") : "–"} dagsobservasjoner. {failed ? "Siste tilgjengelige historikk vises etter oppdateringsfeil." : "Statistikk fra eksisterende historikk-API."}</p>
    </>}
  </section>;
}
