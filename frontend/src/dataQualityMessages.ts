// Public UI descriptions, not diagnostic codes.
const FX_REASONS: Record<string, string> = {
  missing_oslo_close_fx_reference: "Godkjent valutakurs ved børsstenging i Oslo mangler.",
  invalid_oslo_close_fx_reference: "Lagret referansekurs oppfylte ikke kontrollene.",
  missing_fx_after_oslo_close: "Det finnes ingen nyere godkjent valutakurs etter børsstenging.",
  invalid_latest_fx: "Den nyeste valutakursen kunne ikke godkjennes.",
  observation_not_near_oslo_close: "Valutakursens tidsstempel var utenfor det tillatte intervallet rundt børsstenging.",
  capture_not_recorded: "Valutakursen ved siste børsstenging er ikke registrert.",
  awaiting_closer_reference: "En eldre kandidat ble lagret, men ingen gyldig referanse ble etablert.",
  upstream_error: "Valutaleverandøren kunne ikke levere et gyldig svar.",
  provider_error: "Forespørselen til valutaleverandøren feilet eller svaret ble avvist.",
  missing_sanity_reference: "Referansekurs fra Norges Bank manglet for kontroll av valutakursen.",
  deviation_from_official_rate: "Kursen avvek for mye fra Norges Bank-referansen.",
  fx_disabled_or_not_approved: "Innhentingen fra valutaleverandøren er deaktivert eller ikke godkjent.",
  outside_reference_window: "Kontrollen ble utført utenfor det planlagte tidsintervallet.",
};


type OsloFx = { reason?: string | null; capture_reason?: string | null; capture_error_type?: string | null };

function label(labels: Record<string, string>, code: string | null | undefined, fallback: string) {
  return code && Object.hasOwn(labels, code) ? labels[code] : fallback;
}

export function osloFxExplanation(fx: OsloFx) {
  const code = fx.reason === "missing_fx_after_oslo_close"
    ? fx.reason
    : fx.capture_reason && fx.capture_reason !== "already_captured"
      ? fx.capture_reason : fx.reason;
  return label(FX_REASONS, code, "Nødvendig kursgrunnlag er ikke tilgjengelig.")
    + (code === "provider_error" && fx.capture_error_type === "TimeoutError"
      ? " Valutaleverandøren svarte ikke innen fristen." : "")
    + " Valutaeffekten beregnes derfor ikke.";
}

export function snapshotStatusLabel(status?: string | null) {
  return label({HIT: "Tilgjengelig", MISS: "Ikke tilgjengelig"}, status, "Ukjent");
}

export function snapshotReasonLabel(reason?: string | null) {
  if (!reason) return "–";
  return label({
    missing: "Ingen lagret førsteside.",
    invalid_json: "Lagrede data kunne ikke leses.",
    invalid_payload: "Lagrede data har ugyldig innhold.",
    version_mismatch: "Lagrede data har feil formatversjon.",
    missing_or_invalid_components: "Nødvendige datadeler mangler eller er ugyldige.",
    invalid_generated_at: "Tidspunktet for mellomlagring er ugyldig.",
    generated_at_in_future: "Tidspunktet for mellomlagring ligger frem i tid.",
    stale: "Lagrede data er eldre enn tillatt.",
  }, reason, "Lagrede data kunne ikke godkjennes.");
}
