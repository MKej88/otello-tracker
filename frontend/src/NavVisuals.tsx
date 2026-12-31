import { buildNavBridge, finite, visualDomain, waterfallDomain, type VisualItem } from "./navVisualModel";
import { formatNumber } from "./uiFormat";

const fmt = (n?: number | null, digits = 2) => finite(n) ? formatNumber(n, digits) : "–";
const kr = (n?: number | null) => finite(n) ? `${fmt(n)} kr` : "–";
const signedKr = (n: number) => `${n >= 0.005 ? "+" : n <= -0.005 ? "−" : ""}${fmt(Math.abs(n))} kr`;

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
