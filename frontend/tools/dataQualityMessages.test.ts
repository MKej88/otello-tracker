import assert from "node:assert/strict";
import { test } from "node:test";
import { osloFxExplanation, snapshotStatusLabel, snapshotReasonLabel } from "../src/dataQualityMessages.ts";

test("capture failure is explained without diagnostic codes", () => {
  assert.equal(osloFxExplanation({reason:"missing_oslo_close_fx_reference",capture_reason:"capture_not_recorded"}), "Valutakursen ved siste børsstenging er ikke registrert. Valutaeffekten beregnes derfor ikke.");
  assert.match(osloFxExplanation({capture_reason:"provider_error",capture_error_type:"TimeoutError"}), /innen fristen/);
  assert.match(osloFxExplanation({reason:"missing_fx_after_oslo_close",capture_reason:"capture_not_recorded"}), /Ingen nyere|Det finnes ingen nyere/);
  assert.doesNotMatch(osloFxExplanation({capture_reason:"unrecognized_secret",capture_error_type:"RuntimeError"}), /unrecognized|RuntimeError|Feilkode/);
  assert.doesNotMatch(osloFxExplanation({capture_reason:"constructor"}), /function/);
});
test("snapshot status and unknown reasons are translated", () => {
  assert.equal(snapshotStatusLabel("HIT"), "Tilgjengelig");
  assert.equal(snapshotStatusLabel("MISS"), "Ikke tilgjengelig");
  assert.match(snapshotReasonLabel("stale"), /eldre/);
  assert.equal(snapshotReasonLabel("future_internal_code"), "Lagrede data kunne ikke godkjennes.");
});
