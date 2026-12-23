import assert from "node:assert/strict";
import { test } from "node:test";
import { focusPublicationDates } from "../src/focusPublicationSchedule.ts";

test("A reserve observation from 9 December does not claim publication in the 14 December report", () => {
  assert.deepEqual(focusPublicationDates("2026-12-09", "2026-12-23"), {
    publishedDate: null,
    nextExpectedDate: "2026-12-28",
  });
});

test("A confirmed publication date is shown with the next scheduled release", () => {
  assert.deepEqual(focusPublicationDates("2026-10-30", "2026-11-09", "2026-11-03"), {
    publishedDate: "2026-11-03",
    nextExpectedDate: "2026-11-09",
  });
  assert.deepEqual(focusPublicationDates("2026-10-30", "2026-11-03", "2026-11-03"), {
    publishedDate: "2026-11-03",
    nextExpectedDate: "2026-11-09",
  });
});

test("Do not claim that a same-day scheduled Focus report has already been published", () => {
  assert.deepEqual(focusPublicationDates("2026-11-06", "2026-11-09"), {
    publishedDate: null,
    nextExpectedDate: "2026-11-09",
  });
  assert.deepEqual(focusPublicationDates("2026-11-06", "2026-11-10"), {
    publishedDate: null,
    nextExpectedDate: "2026-11-16",
  });
});

test("National holidays move the usual Monday Focus release to Tuesday", () => {
  assert.deepEqual(focusPublicationDates("2026-10-09", "2026-10-12"), {
    publishedDate: null,
    nextExpectedDate: "2026-10-13",
  });
  assert.deepEqual(focusPublicationDates("2026-09-04", "2026-09-07"), {
    publishedDate: null,
    nextExpectedDate: "2026-09-08",
  });
});

test("Outdated snapshots still display the next scheduled publication, not a past date", () => {
  assert.deepEqual(focusPublicationDates("2026-10-30", "2026-11-17"), {
    publishedDate: null,
    nextExpectedDate: "2026-11-23",
  });
});

test("A malformed publication date or one outside the observation window is omitted", () => {
  for (const publication of ["2026-12-30", "2026-12-08", "2026-11-31"]) {
    assert.deepEqual(focusPublicationDates("2026-12-09", "2026-12-23", publication), {
      publishedDate: null,
      nextExpectedDate: "2026-12-28",
    });
  }
});

test("Missing or malformed dates cannot produce misleading publication labels", () => {
  assert.deepEqual(focusPublicationDates(undefined, "2026-11-09"), {
    publishedDate: null,
    nextExpectedDate: null,
  });
  assert.deepEqual(focusPublicationDates("2026-02-30", "2026-11-09"), {
    publishedDate: null,
    nextExpectedDate: null,
  });
  assert.deepEqual(focusPublicationDates("2026-10-30", ""), {
    publishedDate: null,
    nextExpectedDate: null,
  });
});
