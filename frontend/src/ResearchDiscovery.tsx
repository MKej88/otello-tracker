type DiscoveredArticle = { broker: string; title: string; published_date: string; source_url: string; source_kind: "official" | "secondary"; status: "REVIEW_REQUIRED" };
export type ResearchDiscoveryState = { broker: string; checked_date: string; status: string; errors?: string[]; items?: DiscoveredArticle[] };
const brokers = ["XP", "BTG Pactual", "Safra", "Itaú BBA", "Citi"];
const fmtDate = (date?: string) => date ? date.split("-").reverse().join(".") : "Ikke kontrollert";
export default function ResearchDiscovery({ states }: { states: ResearchDiscoveryState[] }) {
  const items = states.flatMap(s => s.items ?? []).sort((a,b) => b.published_date.localeCompare(a.published_date)).slice(0, 8);
  return <section className="card cardStandard consensusResearchDiscovery">
    <div className="cardHeader"><div><span className="label">RAPPORTOVERVÅKNING</span><h2>Oppdagede analyser til kildekontroll</h2></div></div>
    <div className="consensusResearchStatus">{brokers.map(broker => {
      const state = states.find(s => s.broker === broker);
      return <div key={broker}><strong>{broker}</strong><small>{fmtDate(state?.checked_date)}</small><small className={state?.status === "ok" ? "positive" : "neutral"}>{state?.status === "ok" ? "Katalog kontrollert" : state ? "Ufullstendig dekning" : "Avventer første kontroll"}</small></div>;
    })}</div>
    {items.length > 0 ? <div className="consensusUpdateList">{items.map(item => <article key={item.source_url}><time dateTime={item.published_date}>{fmtDate(item.published_date)}</time><div><strong>{item.broker}</strong><span>{item.title}</span><span>{item.source_kind === "official" ? "Meglerkilde" : "Finanspresse"} · Avventer tallkontroll</span></div><a href={item.source_url} target="_blank" rel="noreferrer">Kilde →</a></article>)}</div> : <p className="consensusEmptyInline">Ingen automatisk oppdagede rapporter er registrert ennå.</p>}
    <p className="consensusNote">Én kildekatalog kontrolleres per natt. Rapportdato må være eksplisitt dokumentert. Oppdagelse alene endrer ikke årsestimater, kvartalstall eller kursmål. Citi overvåkes via sekundærkilde; tilgang til original research er ikke bekreftet.</p>
    {states.some(s => s.errors?.length) && <details><summary>Kildediagnostikk</summary>{states.filter(s => s.errors?.length).map(s => <p key={s.broker} className="consensusNote">{s.broker}: {s.errors?.join("; ")}</p>)}</details>}
  </section>;
}
