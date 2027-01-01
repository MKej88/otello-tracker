import "./chart.css";

export function ChartPeriodPicker<Key extends string | number>({
  options, selected, onChange, label = "Velg periode", className = "",
}: {
  options: readonly { key: Key; label: string }[];
  selected: Key;
  onChange: (key: Key) => void;
  label?: string;
  className?: string;
}) {
  return <div className={`chartPeriodPicker ${className}`} role="group" aria-label={label}>
    {options.map(option => <button key={option.key} type="button" aria-pressed={option.key === selected}
      onClick={() => onChange(option.key)}>{option.label}</button>)}
  </div>;
}
