import { useSyncExternalStore, type ReactNode } from "react";

const compact = "(max-width: 850px)";
function subscribe(update: () => void) {
  const query = window.matchMedia(compact);
  query.addEventListener("change", update);
  return () => query.removeEventListener("change", update);
}

function isCompact() {
  return window.matchMedia(compact).matches;
}

export default function MobileDetails({ title, children }: { title: string; children: ReactNode }) {
  const mobile = useSyncExternalStore(subscribe, isCompact, () => false);
  if (!mobile) return <>{children}</>;
  return (
    <details className="mobileDetails">
      <summary>{title}</summary>
      {children}
    </details>
  );
}
