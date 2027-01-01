import assert from "node:assert/strict";
import test from "node:test";
import { currentPeriodNetCash, netCashUnavailableReason, reportedQ3Jcp, jcp2026Quarter, jcpStatus, verifiedReportedCash } from "../src/bemobiCashQuality.ts";

test("3Q26 bad 2025-as-cash is suppressed across derived figures", () => {
  assert.equal(verifiedReportedCash({ period: "3Q26", cash_mbrl: 2025 }), null);
  assert.equal(verifiedReportedCash({ period: "3Q26", cash_mbrl: 319, cash_quality: "REJECTED_IMPLAUSIBLE_CASH" }), null);
  assert.equal(verifiedReportedCash({ period: "3Q26", cash_mbrl: 319, cash_quality: "OFFICIAL_REPORTED" }), 319);
  assert.equal(verifiedReportedCash({ cash_mbrl: NaN }), null);
  assert.equal(verifiedReportedCash({ cash_mbrl: 0 }), null);
});

test("net cash is not relabelled 3Q26 from a 2Q26 EV anchor", () => {
  const report = { period: "3Q26", cash_mbrl: 319 };
  const stale = { net_cash_mbrl: 287.2, ev_anchor_period: "2Q26" };
  assert.deepEqual(currentPeriodNetCash(report, stale), { value: null, basis: "unavailable" });
  assert.deepEqual(currentPeriodNetCash(report, {
    ...stale, ev_anchor_period: "3Q26",
  }), { value: 287.2, basis: "current_anchor" });
});

test("matching 3Q26 CVM net debt takes precedence over older anchor", () => {
  const result = currentPeriodNetCash(
    { period: "3Q26", cash_mbrl: 319 },
    {
      net_cash_mbrl: 287.2, ev_anchor_period: "2Q26",
      source_quarters: [{ period: "2Q26", reported_net_debt_mbrl: -286.8 },
        { period: "3Q26", reported_net_debt_mbrl: -277.8 }],
    },
  );
  assert.deepEqual(result, { value: 277.8, basis: "reported_quarter" });
});

test("net cash cannot exceed actual cash balance", () => {
  assert.deepEqual(currentPeriodNetCash(
    { period: "3Q26", cash_mbrl: 319 },
    { ev_anchor_period: "3Q26", net_cash_mbrl: 500 },
  ), { value: null, basis: "unavailable" });
});

test("3Q26 JCP uses only confirmed company action, never old 16.19 tracker estimate", () => {
  const confirmed = {
    type: "JCP",
    announcement_date: "2026-11-12",
    ex_date: "2026-11-18",
    gross_total_mbrl: 16,
  };
  assert.equal(reportedQ3Jcp(confirmed), 16);
  assert.equal(reportedQ3Jcp({ ...confirmed, type: "DIVIDEND" }), null);
  assert.equal(reportedQ3Jcp({ ...confirmed, ex_date: "2026-08-17" }), null);
  assert.equal(reportedQ3Jcp({ ...confirmed, gross_total_mbrl: null }), null);
  assert.equal(reportedQ3Jcp(undefined), null);
});

test("CVM-only current quarter is used for net cash, without older EV anchor", () => {
  const report = { period: "3Q26", cash_mbrl: 319 };
  const valuation = {
    ev_anchor_period: "2Q26", net_cash_mbrl: 287.2,
    source_quarters: [{ period: "2Q26", reported_net_debt_mbrl: -287.2 }],
    reported_balance_quarters: [
      { period: "2Q26", reported_net_debt_mbrl: -287.2 },
      { period: "3Q26", reported_net_debt_mbrl: -275 },
    ],
  };
  assert.deepEqual(currentPeriodNetCash(report, valuation), {
    value: 275, basis: "reported_quarter",
  });
  assert.equal(netCashUnavailableReason(report, valuation), null);
});

test("unverified current-quarter debt has an explicit period-specific explanation", () => {
  const report = { period: "3Q26", cash_mbrl: 319 };
  const valuation = {
    ev_anchor_period: "2Q26", net_cash_mbrl: 287.2,
    reported_balance_quarters: [{ period: "3Q26", reported_net_debt_mbrl: null }],
  };
  const explanation = netCashUnavailableReason(report, valuation);
  assert.match(explanation ?? "", /3Q26/);
  assert.match(explanation ?? "", /2Q26/);
  assert.deepEqual(currentPeriodNetCash(report, valuation), {
    value: null, basis: "unavailable",
  });
});


test("Q4 vedtak erstatter prognosen uten å skjule Q3 eller telle samme vedtak to ganger", () => {
  const q3 = {type: "JCP", announcement_date: "2026-11-12", ex_date: "2026-11-18",
    gross_total_mbrl: 16, source_url: "https://example.com/q3"};
  const q4 = {type: "JCP", announcement_date: "2026-12-11", ex_date: "2026-12-17",
    gross_total_mbrl: 24, source_url: "https://example.com/q4"};
  assert.equal(jcp2026Quarter([q4,q3], q4, 3)?.gross_total_mbrl, 16);
  assert.equal(jcp2026Quarter([q4,q3], q4, 4)?.gross_total_mbrl, 24);
  assert.equal(jcp2026Quarter([q4,q4,q3], q4, 4), null);
  assert.equal(jcp2026Quarter([{...q4,source_url:null}], q4, 4), null);
  assert.equal(jcp2026Quarter([], q4, 4), null);
  assert.equal(jcp2026Quarter(undefined, q4, 4)?.gross_total_mbrl, 24);
  assert.equal(jcp2026Quarter(undefined, q4, 3), null);
});

test("JCP follows payment date and matching cash receipt, including Q1 without announcement date", () => {
  const first = {type: "JCP", ex_date: "2026-05-18", gross_total_mbrl: 16,
    payment_date: "2026-05-27", source_url: "https://example.org/notice", booked: true};
  const second = {...first, announcement_date: "2026-08-11", ex_date: "2026-08-17", payment_date: "2026-08-28"};
  assert.equal(jcp2026Quarter([second, first], null, 1), first);
  assert.equal(jcp2026Quarter([second, first], null, 2), second);
  assert.equal(jcpStatus(first, "2026-05-26"), "Annonsert");
  assert.equal(jcpStatus(first, "2026-05-27"), "Utbetalt");
  assert.equal(jcpStatus({...first, booked: false}, "2027-01-01"), "Ikke bekreftet");
  assert.equal(jcpStatus(null, "2027-01-01"), "Avventer");
});

test("Q1 and Q2 estimates can use documented history from an older dashboard", () => {
  const q1 = {type: "JCP", ex_date: "2026-05-18", payment_date: "2026-05-27",
    gross_mbrl: 16, source_url: "https://example.org/q1"};
  const q2 = {...q1, ex_date: "2026-08-17", payment_date: "2026-08-28"};
  const events = [q1, q2];
  for (const quarter of [1, 2] as const) {
    assert.equal(jcp2026Quarter([], null, quarter, events)?.gross_total_mbrl, 16);
  }
  assert.equal(jcp2026Quarter([], null, 1, [q1, q1]), null);
  assert.equal(jcp2026Quarter([], null, 1, [{...q1, source_url: null}]), null);
  assert.equal(jcp2026Quarter([{...q1, gross_total_mbrl: 0}], null, 1, events), null);
});
