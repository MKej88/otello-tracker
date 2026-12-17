# Production performance follow-up (2026-11-22)

## Observations and priorities
- All 12 page-load medians remain relatively stable. Most variable latency is from Cloudflare cache misses.
- `/api/fx/dashboard`: last 7-day first non-HIT median approximately 2,176 ms; several individual requests exceeded 3 s. Edge HIT responses are much faster.
- `/api/buybacks/dashboard`: first non-HIT median increased from 710 to 1,177 ms. Endpoint uses a precomputed snapshot; do not assume the financial model was recalculated on every request.
- `/api/dashboard/discount-history?days=365&max_points=72`: cache hit in the precomputed NAV period can still entail D1 lookup time. The same path also has a separate Cloudflare cache.
- Overview: occasional >250 ms main-thread tasks. Network time for JavaScript files is not a CPU measurement.
- Cloudflare migration `0005_performance_indexes.sql` already has a matching *expression index* on `substr(observed_at, 1, 10)`. Do **not** rewrite the FX SQL date filter without an EXPLAIN QUERY PLAN against real production-like D1 data.

## Changes prepared
1. Independent historical BRL/USD and approved intraday FX quote reads now overlap via asyncio.gather. Financial values and selection precedence are unchanged.
2. Allow-listed FX stage and D1 timings are exposed in Server-Timing when the Worker runs. Stages: latest-date lookup, BRL history, USD history, indicative quote, computation, handler, D1 query count and total D1 read duration. The overlapping phases **must not be summed**.
3. D1 aggregates in the existing Worker diagnostic header now cover FX, precomputed NAV discount history and buyback snapshot alongside the previous two endpoints.
4. Synthetic JSON and job summaries include the FX breakdown and maximum individual long-task duration for Overview.
5. An **opt-in**, separate EU runner job is defined but does not run unless explicitly provisioned.

## Verify post-deployment
- Inspect first non-HIT (MISS / EXPIRED / REVALIDATED / DYNAMIC / BYPASS) alongside CF-Ray and Cloudflare datacenter. Compare `fx_handler`, `fx_d1`, and the stage timings.
- If D1 reads dominate, investigate query plans, size of historical series, and materialization. If the Worker/handler is fast but send-to-header is slow, investigate Worker start, Cloudflare route, and network before changing SQL.
- Compare `otello_req_d1` and `otello_req_reads` for buybacks and NAV history; verify snapshot HIT versus live fallback separately.
- For Overview, correlate `longTaskMaxMs`, `longTaskTotalMs`, and any independent CPU sample with the same test run. Production assets are minified, so a private source map may be necessary to identify functions confidently.
- Reassess after a full additional week; do not claim real-user P95 from synthetic samples.

## Enable European synthetic runner
Register a **trusted self-hosted** Linux x64 GitHub Actions runner physically hosted in Europe, assign custom label `otello-eu`, and install Chrome/Chromium. Enforce suitable security controls and restricted egress. Then set the GitHub repository variable `OTELLO_EU_RUNNER_ENABLED=true`. Until both are present the optional job is skipped. The EU job produces its own `otello-production-performance-eu` artifact and does not enter the original US-based trend comparison.

## Real-user monitoring and privacy
**No real-user beacon or collection is enabled in this change.** Before enabling real-user telemetry, select an appropriate service and retention policy (e.g. Cloudflare Web Analytics), assess privacy/GDPR and the information shown to users, and deploy its account-specific configuration through the site owner. Avoid collecting client identifiers, user-facing query parameters or finance payloads. Keep real-user measurements separate from synthetic measurements.

## News cold reads, 16 December 2026 (#1147)

In the 14 days ending 16 December at 18:30 UTC, 17 scheduled workflow 12 runs on GitHub-hosted runners had a first MISS followed by two HITs. The median first MISS was 1,965 ms and the median of the per-run HIT medians was 25 ms. The first and last seven days had MISS medians of 2,235 and 1,703 ms (9 and 8 runs). This excludes manual and PR measurements and predates this patch. Edge locations vary across runs.

| Scheduled run | Edge | MISS ms | Python fetch ms | Send-to-header outside fetch ms | D1 reads | Rows |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| [6 Dec](https://github.com/MKej88/otello-tracker/actions/runs/47590445636) | IAD | 1879 | 215 | 1657 | 10 | 2530 |
| [8 Dec](https://github.com/MKej88/otello-tracker/actions/runs/48142469025) | SEA | 2485 | 2202 | 281 | 9 | 2538 |
| [13 Dec](https://github.com/MKej88/otello-tracker/actions/runs/49174637709) | IAD | 1058 | 184 | 872 | 7 | 2565 |
| [15 Dec](https://github.com/MKej88/otello-tracker/actions/runs/49455703455) | MSP | 1965 | 260 | 1701 | 7 | 2567 |
| [16 Dec AM](https://github.com/MKej88/otello-tracker/actions/runs/49705520453) | MSP | 1394 | 255 | 1135 | 7 | 2569 |
| [16 Dec PM](https://github.com/MKej88/otello-tracker/actions/runs/49865201549) | CMH | 2207 | 1374 | 831 | 7 | 2571 |

The residual includes network, routing and possible startup time. D1 durations overlap and cannot be subtracted as a sum. In CMH the IR path took 1,374 ms versus 167 ms for runtime state and news pages. All six scheduled runs with phase timings ended on the IR path. Since #1067 that path synchronously imported the translation engine and pypdf solely to validate an object key, between the shared state read and the IR documents query. Five fresh local CPython 3.12 processes after importing app, news_events and bemobi_ir_translation_intake measured median import times of 78.2 ms for the engine and 0.2 ms for the extracted key module. This isolates avoidable work. The production gain depends on isolate reuse and D1 latency. Compare future scheduled MISS samples by edge, IR and page time, external residual and row counts, retaining the same TTL and thresholds.

### Eligibility for the trend comparison

The 17 runs above describe the API samples available in the logs. Eight later encountered HTTP 429 during same-session browser navigation and recovered on retry. Workflow 12 excludes the entire run in this case, even if the news API returned 200 on all three attempts. Applying this exclusion to the same fixed 14-day window gives the following results.

| Scheduled samples without HTTP 429 | Runs | Median first MISS (ms) | Median HIT (ms) | Median Python fetch (ms) | Median residual (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| First seven days | 6 | 2,066.5 | 21 | 562.5 | 1,208 |
| Last seven days | 3 | 2,255 | 27 | 315 | 1,930 |
| Entire window | 9 | 2,254 | 26 | 483 | 1,657 |

Only [15 December in MSP](https://github.com/MKej88/otello-tracker/actions/runs/49455703455/job/152240035199) has both phase timings and no rate limiting. The [manual check after #1262](https://github.com/MKej88/otello-tracker/actions/runs/49875328951/job/153696294619) in LAX measured a 1,648 ms MISS, 47 ms HIT, 299 ms for IR and 834 ms for the news page query. It also hit HTTP 429 during navigation. Neither the lower median of all eight recent API samples nor this manual check establishes a sustained improvement.

Ten cold browser probes in eight runs repeated a page load after Chrome left its temporary profile nonempty. The monitor now retries removal of the same directory once on `ENOTEMPTY`. Persistent cleanup errors still fail the attempt. It waits 12 seconds between the twelve independent browser loads and the separate navigation session, up from three seconds. The API measurements precede both browser phases. Click timings, the 429 exclusion, regression thresholds and cache policy are unchanged.

### First scheduled observation after #1262 and #1269

The [17 December job](https://github.com/MKej88/otello-tracker/actions/runs/49945707885/job/153944767021) and the [5 December job](https://github.com/MKej88/otello-tracker/actions/runs/47541254638/job/145739799275) used the GitHub-hosted runner and DFW edge. Both delivered MISS, HIT, HIT without a 429 exclusion.

| UTC | MISS ms | HIT median ms | Python fetch ms | Send-to-header outside fetch ms | D1 reads | Rows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 5 Dec | 2,254 | 35 | 642 | 1,610 | 10 | 2,530 |
| 17 Dec | 762 | 22 | 561 | 194 | 7 | 2,571 |

On 17 December, runtime state took 204 ms, IR 424 ms and the news query 561 ms. Other endpoints in DFW had a median residual of 693 ms. The total MISS improved by 1,492 ms. Most of the difference occurred outside the timed Python fetch, and the number of reads had already fallen before #1262. This pair alone cannot establish causation or sustained recovery. The monitor reported a seven-day MISS median of 1,965 ms versus 2,254 ms in the previous window. Continue comparing scheduled runs without HTTP 429.
