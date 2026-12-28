import { useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { cachedDateTimeFormatter, formatDate, formatDateTime, formatNumber } from "./uiFormat";
import { chartAxisDigits, chartDatePositions, chartYAxis, CHART_DAY, nearestChartIndex, type ChartPoint } from "./chartScale";
import "./chart.css";

type Tone = "primary" | "secondary" | "warning" | "light" | "positive" | "negative";
type Series = {
  label: string;
  segments: readonly (readonly ChartPoint[])[];
  tone?: Tone;
  shape?: "line" | "step" | "bar" | "dot";
  style?: "reference" | "forecast" | "forecastLow" | "forecastHigh";
  markLatest?: boolean;
};

type Plot = {
  x: (value: number) => number;
  y: (value: number) => number;
  left: number; right: number; top: number; bottom: number; barWidth: number;
};

type Props = {
  label: string;
  series: readonly Series[];
  unit: string;
  precision?: number;
  size?: "regular" | "compact" | "intraday" | "spark";
  yAxis?: ReturnType<typeof chartYAxis>;
  className?: string;
  xDomain?: readonly [number, number];
  categories?: readonly { x: number; label: string }[];
  formatX?: (value: number) => string;
  formatAxis?: (value: number, step: number) => string;
  formatValue?: (value: number) => string;
  references?: readonly { value: number; tone?: Tone; solid?: boolean }[];
  band?: readonly [number, number];
  includeZero?: boolean;
  extraTop?: boolean;
  backdrop?: (plot: Plot) => ReactNode;
  foreground?: (plot: Plot) => ReactNode;
  extraValues?: (value: number) => readonly { label: string; value: string }[];
  legend?: ReactNode;
};

const hourOptions = { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Oslo" } as const;
const axisDate = (value: number, span: number, intraday: boolean) => {
  const date = new Date(value);
  if (intraday && span <= CHART_DAY) return cachedDateTimeFormatter("nb-NO", hourOptions).format(date);
  if (intraday) return cachedDateTimeFormatter("nb-NO", { ...hourOptions, day: "numeric", month: "numeric" }).format(date);
  if (span <= 100 * CHART_DAY) return formatDate(date.toISOString()).slice(0, 5);
  if (span >= 3 * 365 * CHART_DAY) return String(date.getUTCFullYear());
  return cachedDateTimeFormatter("nb-NO", { month: "short", year: "2-digit", timeZone: "UTC" }).format(date);
};

const unitValue = (value: string, unit: string) => unit === "×" ? value + unit : unit ? value + " " + unit : value;

function xLabels(ticks: readonly { x: number; label: string }[], x: Plot["x"], left: number, right: number, categorical: boolean) {
  const candidates = ticks.map((tick, i) => {
    const position = x(tick.x);
    const space = tick.label.length * 7;
    const anchor: "start" | "middle" | "end" = categorical ? (position - space / 2 < left ? "start" : position + space / 2 > right ? "end" : "middle")
      : i === 0 ? "start" : i === ticks.length - 1 ? "end" : "middle";
    const start = position - (anchor === "start" ? 0 : anchor === "end" ? space : space / 2);
    return { ...tick, position, anchor, start, end: start + space };
  });
  const first = candidates[0], last = candidates.at(-1);
  if (!first || !last) return [];
  if (first === last || last.start <= first.end + 12) return [first];
  const visible = [first];
  for (const tick of candidates.slice(1, -1)) {
    if (tick.start >= visible.at(-1)!.end + 12 && tick.end <= last.start - 12 && tick.label !== last.label && tick.label !== visible.at(-1)!.label) visible.push(tick);
  }
  if (last.label !== visible.at(-1)!.label || categorical) visible.push(last);
  return visible;
}

function seriesPath(points: readonly ChartPoint[], plot: Plot, step: boolean) {
  return points.map(({ x, value }, i) => {
    const px = plot.x(x).toFixed(1), py = plot.y(value).toFixed(1);
    return i === 0 ? `M${px},${py}` : step ? `H${px}V${py}` : `L${px},${py}`;
  }).join("");
}

export function DataChart({
  label, series, unit, precision = 2, size = "regular", className = "", xDomain, categories,
  formatX, formatAxis, formatValue, references, band, includeZero, yAxis, extraTop, backdrop, foreground, extraValues, legend,
}: Props) {
  const wrapper = useRef<HTMLDivElement>(null);
  const instructionId = useId();
  const [width, setWidth] = useState(600);
  const [pointerX, setPointerX] = useState<number | null>(null);
  const [keyboardX, setKeyboardX] = useState<number | null>(null);
  useLayoutEffect(() => {
    const node = wrapper.current;
    if (!node) return;
    const measure = () => {
      const next = Math.floor(node.getBoundingClientRect().width);
      if (next > 0) setWidth(next);
    };
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const prepared = useMemo(() => {
    const samples = new Map<number, { series: Series; point: ChartPoint }[]>();
    const values: number[] = [];
    const marks = series.map(item => {
      const points = item.segments.flat();
      for (const point of points) {
        const row = { series: item, point };
        const entries = samples.get(point.x);
        if (entries) entries.push(row);
        else samples.set(point.x, [row]);
        values.push(point.value);
        if (point.from != null) values.push(point.from);
      }
      return { item, points, latest: item.markLatest === false ? undefined : points.at(-1) };
    });
    return { samples, values, marks, positions: [...samples.keys()].sort((a, b) => a - b) };
  }, [series]);

  const { positions, samples } = prepared;
  const first = xDomain?.[0] ?? positions[0] ?? 0;
  const last = xDomain?.[1] ?? positions.at(-1) ?? first;
  const span = last - first;
  const intraday = size === "intraday";
  const height = intraday ? 136 : size === "spark" ? 112 : size === "compact" ? 210 : width < 520 ? 244 : 300;
  const formattedValue = (value: number) => formatValue?.(value) ?? unitValue(formatNumber(value, precision), unit);

  const drawing = useMemo(() => {
    const axis = yAxis ?? chartYAxis([...prepared.values, ...(references?.map(r => r.value) ?? []), ...(band ?? [])],
      size === "spark" ? 2 : size === "regular" && width >= 520 ? 5 : 4, includeZero, precision === 0 ? 1 : 0);
    const yTicks = axis.ticks.map(value => ({
      value,
      text: formatAxis?.(value, axis.step) ?? unitValue(formatNumber(value, chartAxisDigits(axis.step)), unit),
    }));
    const left = Math.max(34, ...yTicks.map(tick => tick.text.length * 7 + 13));
    const right = Math.max(left + 1, width - 10);
    const top = extraTop ? 36 : 15, bottom = height - 30;
    const x = (value: number) => span > 0 ? left + (value - first) / span * (right - left) : (left + right) / 2;
    const y = (value: number) => bottom - (value - axis.min) / (axis.max - axis.min) * (bottom - top);
    const ticks = categories ?? chartDatePositions(first, last, Math.max(2, Math.floor((right - left) / 92) + 1), intraday)
      .map(value => ({ x: value, label: axisDate(value, span, intraday) }));
    const barWidth = Math.max(1, Math.min(32, (right - left) / Math.max(1, positions.length) * .62));
    const plot = { x, y, left, right, top, bottom, barWidth };
    const content = <>
      {band && <rect className="dataChartBand" x={left} y={y(Math.max(...band))} width={right - left} height={Math.abs(y(band[0]) - y(band[1]))} />}
      {yTicks.map(({ value, text }) => <g key={value}>
        <line className="dataChartGrid" x1={left} x2={right} y1={y(value)} y2={y(value)} />
        <text className="dataChartAxis" x={left - 8} y={y(value) + 4} textAnchor="end">{text}</text>
      </g>)}
      <line className="dataChartGrid dataChartBaseline" x1={left} x2={right} y1={bottom} y2={bottom} />
      {xLabels(ticks, x, left, right, Boolean(categories)).map(tick => <g key={tick.x}>
        <line className="dataChartGrid" x1={tick.position} x2={tick.position} y1={bottom} y2={bottom + 4} />
        <text className="dataChartAxis" x={tick.position} y={bottom + 19} textAnchor={tick.anchor}>{tick.label}</text>
      </g>)}
      {backdrop?.(plot)}
      {references?.map((ref, i) => <line key={i} className={`dataChartReference ${ref.solid ? "solid" : ""}`} data-tone={ref.tone}
        x1={left} x2={right} y1={y(ref.value)} y2={y(ref.value)} />)}
      {prepared.marks.map(({ item, points, latest }, i) => <g key={i} data-tone={item.tone} data-series-style={item.style}>
        {item.shape === "bar" ? points.map(point => {
          const base = y(point.from ?? 0), end = y(point.value);
          return <rect key={point.x} className="dataChartBar" x={x(point.x) - barWidth / 2} y={Math.min(base, end)}
            width={barWidth} height={Math.max(1, Math.abs(base - end))} rx="2" />;
        }) : item.segments.map((segment, j) => segment.length > 1 && item.shape !== "dot"
          ? <path key={j} className="dataChartLine" d={seriesPath(segment, plot, item.shape === "step")} />
          : <g key={j}>{segment.map(point => <circle key={point.x} className="dataChartPoint" cx={x(point.x)} cy={y(point.value)} r="2.8" />)}</g>)}
        {latest && <g className="dataChartLatest" data-date={latest.x}>
          <circle className="dataChartLatestHalo" cx={x(latest.x)} cy={y(latest.value)} r="7" />
          <circle className="dataChartLatestDot" cx={x(latest.x)} cy={y(latest.value)} r="4" />
        </g>}
      </g>)}
    </>;
    return { plot, content, controls: foreground?.(plot) };
  }, [prepared, positions, references, band, categories, formatAxis, includeZero, yAxis, unit, precision, size, width, height, first, last, span, intraday, extraTop, backdrop, foreground]);

  const { x, y, left, right, top, bottom } = drawing.plot;
  const activeX = pointerX ?? keyboardX;
  const active = activeX == null ? undefined : samples.get(activeX);
  const dateLabel = (px: number) => formatX?.(px) ?? (intraday
    ? formatDateTime(new Date(px))
    : formatDate(new Date(px).toISOString().slice(0, 10)));
  const lines = activeX == null || !active ? [] : [
    ...active.map(({ series: item, point }) => ({
      label: item.label, value: point.displayValue ?? formattedValue(point.value), tone: item.tone ?? "primary", detail: point.detail,
    })),
    ...(extraValues?.(activeX) ?? []).map(row => ({ ...row, tone: undefined, detail: undefined })),
  ];
  const onPointer = (event: PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    const px = (event.clientX - bounds.left) * width / bounds.width;
    const py = (event.clientY - bounds.top) * height / bounds.height;
    if (px < left - 5 || px > right + 5 || py < top || py > bottom) {
      setPointerX(null);
      return;
    }
    setPointerX(positions[nearestChartIndex(positions, first + (px - left) / (right - left) * span)] ?? null);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Escape") { setKeyboardX(null); setPointerX(null); return; }
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    setPointerX(null);
    setKeyboardX(current => {
      const index = current == null ? positions.length - 1 : nearestChartIndex(positions, current);
      const next = event.key === "Home" ? 0 : event.key === "End" ? positions.length - 1 : index + (event.key === "ArrowLeft" ? -1 : 1);
      return positions[Math.max(0, Math.min(positions.length - 1, next))] ?? null;
    });
  };
  const latest = prepared.marks.find(mark => mark.latest)?.latest;
  const cursor = activeX == null ? 0 : x(activeX);
  const narrow = width <= 440;
  const selectedY = active?.length ? y(active[0].point.value) : bottom;
  const tooltipBelow = narrow && selectedY < (top + bottom) / 2;

  return <div className={`dataChart ${className}`} ref={wrapper} tabIndex={0} role="group" aria-label={label} data-observation-count={positions.length}
    aria-describedby={instructionId} onFocus={event => {
      if (event.target === event.currentTarget && event.currentTarget.matches(":focus-visible")) setKeyboardX(latest?.x ?? positions.at(-1) ?? null);
    }} onBlur={() => { setKeyboardX(null); setPointerX(null); }} onKeyDown={onKeyDown}>
    <span id={instructionId} className="visuallyHidden">
      Bruk venstre og høyre piltast for å velge en observasjon.
      {latest && ` Siste observasjon ${dateLabel(latest.x)}, ${formattedValue(latest.value)}.`}
    </span>
    <span className="visuallyHidden" aria-live="polite">{keyboardX != null && pointerX == null && lines.length > 0
      ? [dateLabel(keyboardX), ...lines.map(row => `${row.label} ${row.value}${row.detail ? `. ${row.detail}` : ""}`)].join(". ") : ""}</span>
    <div className="dataChartPlot">
      <svg className="dataChartSvg" viewBox={`0 0 ${width} ${height}`} width={width} height={height}
        role={foreground ? "group" : undefined} aria-hidden={foreground ? undefined : true} onPointerMove={onPointer} onPointerDown={onPointer}
        onPointerLeave={event => { if (event.pointerType !== "touch") setPointerX(null); }} onPointerCancel={() => setPointerX(null)}>
        <g aria-hidden="true">{drawing.content}</g>
        {drawing.controls}
        {activeX != null && active?.length && <g className="dataChartCrosshair" aria-hidden="true">
          <line x1={cursor} x2={cursor} y1={top} y2={bottom} />
          <line x1={left} x2={right} y1={selectedY} y2={selectedY} />
          {active.map(({ series: item, point }, i) => <circle key={i} data-tone={item.tone} cx={cursor} cy={y(point.value)} r="4.5" />)}
        </g>}
      </svg>
      {activeX != null && lines.length > 0 && <div className="dataChartTooltip"
        style={{ left: narrow ? undefined : cursor, top: tooltipBelow ? undefined : top + 5,
          bottom: tooltipBelow ? height - bottom + 5 : undefined }}
        data-side={cursor > width / 2 ? "left" : "right"} aria-hidden="true">
        <strong>{dateLabel(activeX)}</strong>
        {lines.map((row, i) => <div className="dataChartReadout" key={i}>
          <span data-tone={row.tone}>{row.label}</span><b>{row.value}</b>
          {row.detail && <small>{row.detail}</small>}
        </div>)}
      </div>}
    </div>
    {legend}
  </div>;
}
