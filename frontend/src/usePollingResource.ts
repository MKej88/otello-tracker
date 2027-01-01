import { useEffect, useState } from "react";
import { cachePreloadedJson, fetchPreloadedJson, readPreloadedJson } from "./navigationDataPreload";
import {
  getCachedDashboardComponentForUrl,
  rememberDashboardPoll,
  subscribeDashboardRevalidation,
} from "./dashboardBootstrapFetch";
import { shouldRunScheduledPoll, subscribePageResumeRefresh } from "./pageResumeRefresh";
import { readShortLivedResource, retainShortLivedResource } from "./shortLivedResourceCache";

export type PollingResourceState<T> = {
  data: T | null;
  refreshFailed: boolean;
  lastUpdatedAt: Date | null;
};

export function usePollingResource<T>(
  url: string,
  intervalMs: number,
  usePreloadedInitial = false,
  retryWhen?: (data: T) => boolean,
): PollingResourceState<T> {
  const [data, setData] = useState<T | null>(() => (
    usePreloadedInitial ? getCachedDashboardComponentForUrl<T>(url)
      ?? readPreloadedJson<T>(url)
      ?? readShortLivedResource<T>(url) : null
  ));
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  useEffect(() => {
    let active = true;
    let inFlight = false;
    let firstLoad = true;
    let pendingFreshRefresh = false;
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof window.setTimeout> | null = null;

    const load = async (forceFresh = false) => {
      if (!forceFresh && !shouldRunScheduledPoll(document.visibilityState)) return;
      if (inFlight) {
        // The tab may resume while an older request is still in flight.
        if (forceFresh) pendingFreshRefresh = true;
        return;
      }
      if (timer !== null) window.clearTimeout(timer);
      inFlight = true;
      let retrySoon = false;
      const currentController = new AbortController();
      controller = currentController;

      try {
        let result: T;
        if (firstLoad && usePreloadedInitial && !forceFresh) {
          result = await fetchPreloadedJson<T>(url);
        } else {
          const response = await fetch(url, {
            signal: currentController.signal,
            cache: forceFresh ? "no-store" : "default",
          });
          if (!response.ok) {
            throw new Error(`Polling API-feil: ${response.status}`);
          }
          result = await response.json() as T;
        }
        firstLoad = false;
        if (!active) return;
        retrySoon = retryWhen?.(result) ?? false;
        if (!retrySoon) {
          // A resume refresh bypasses the navigation cache. Keep the next view in sync.
          if (forceFresh && usePreloadedInitial) cachePreloadedJson(url, result);
          if (usePreloadedInitial) rememberDashboardPoll(url, result);
          retainShortLivedResource(url, result);
        }
        setData(result);
        setRefreshFailed(false);
        setLastUpdatedAt(new Date());
      } catch (error) {
        if (!active) return;
        if (error instanceof DOMException && error.name === "AbortError") return;
        setRefreshFailed(true);
        retrySoon = retryWhen !== undefined;
      } finally {
        if (controller === currentController) controller = null;
        inFlight = false;
        if (active && shouldRunScheduledPoll(document.visibilityState)) {
          const refreshOnResume = pendingFreshRefresh;
          pendingFreshRefresh = false;
          timer = window.setTimeout(() => {
            // Never poll from a timer that expired while the tab was hidden.
            if (shouldRunScheduledPoll(document.visibilityState)) void load(refreshOnResume);
          }, refreshOnResume ? 0 : retrySoon ? Math.min(intervalMs, 60_000) : intervalMs);
        }
      }
    };

    void load();
    const unsubscribeRevalidation = subscribeDashboardRevalidation<T>(url, (result) => {
      if (!active) return;
      setData(result);
      setRefreshFailed(false);
      setLastUpdatedAt(new Date());
    });
    const unsubscribePageResume = subscribePageResumeRefresh(() => {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
      void load(true);
    });
    return () => {
      active = false;
      if (timer !== null) window.clearTimeout(timer);
      unsubscribePageResume();
      unsubscribeRevalidation?.();
      controller?.abort();
    };
  }, [url, intervalMs, usePreloadedInitial, retryWhen]);

  return { data, refreshFailed, lastUpdatedAt };
}
