export type BuybackProgressPoint = { date: string; shares: number };
export type Tempo = { key: "slow" | "base" | "fast"; label: string; pace: number | null; date: string | null; points: BuybackProgressPoint[]; beyond: boolean; reason?: string };
const dayMs=86_400_000;
export function buybackDate(value?: string | null): number | null {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const t=Date.parse(value+"T00:00:00Z");
  return Number.isFinite(t)&&new Date(t).toISOString().slice(0,10)===value?t:null;
}
const iso=(t:number)=>new Date(t).toISOString().slice(0,10);
const positive=(n?:number|null): n is number => typeof n==="number"&&Number.isFinite(n)&&n>0;
const whole=(n?:number|null): n is number => typeof n==="number"&&Number.isSafeInteger(n)&&n>=0;

export function cashCapacityShares(cashMnok: number, bufferMnok: number, priceNok: number): number {
  // Convert before subtracting to preserve small balances near the buffer.
  const availableNok = Math.max(0, cashMnok * 1_000_000 - bufferMnok * 1_000_000);
  return Math.floor(availableNok / priceNok);
}

export function simulateBuyback(nav?:number|null, outstanding?:number|null, remaining?:number|null, price?:number|null, cap?:number|null) {
  if (!positive(nav)||!whole(outstanding)||outstanding<=0||!whole(remaining)||remaining>=outstanding||!positive(price)||!positive(cap)||price>cap) return null;
  const cash=price*remaining;
  const after=(nav*outstanding-cash)/(outstanding-remaining);
  if(!Number.isFinite(after)||after<0) return null;
  return {cash,after,effect:after-nav,pct:(after/nav-1)*100};
}

export function priceGate(last?:number|null,cap?:number|null) {
  if(!positive(last)||!positive(cap)) return {state:"unknown" as const,headroom:null};
  return {state:last>cap?"blocked" as const:last===cap?"at" as const:last>=cap*.95?"tight" as const:"open" as const,headroom:(cap/last-1)*100};
}

export function verifiedProgress(rows:BuybackProgressPoint[], start?:string|null, latest?:string|null, cumulative?:number|null, maximum?:number|null):BuybackProgressPoint[] {
  const first=buybackDate(start), last=buybackDate(latest);
  if(first===null||last===null||first>last||!whole(cumulative)||!whole(maximum)||maximum<=0||cumulative>maximum) return [];
  const byDate=new Map<string,BuybackProgressPoint>();
  for(const row of rows) {
    const t=buybackDate(row.date);
    if(t===null||t<first||t>last||!whole(row.shares)||row.shares>maximum) continue;
    byDate.set(row.date,row);
  }
  const points=[...byDate.values()].sort((a,b)=>a.date.localeCompare(b.date));
  if(!points.length||points.at(-1)?.date!==latest||points.at(-1)?.shares!==cumulative||points.some((p,i)=>i>0&&p.shares<points[i-1].shares)) return [];
  return points;
}

export function completionTempos({asOf,latest,firstEnd,remaining,maximum,deadline,low,base,high,allowed}:{
  asOf?:string|null;latest?:string|null;firstEnd?:string|null;remaining?:number|null;maximum?:number|null;deadline?:string|null;
  low?:number|null;base?:number|null;high?:number|null;allowed:boolean;
}):Tempo[] {
  const today=buybackDate(asOf), actual=buybackDate(latest), end=buybackDate(firstEnd), limit=buybackDate(deadline);
  const result:Tempo[]=[];
  for(const [key,label,pace] of [["slow","Lavt tempo",low],["base","Normalt tempo",base],["fast","Høyt tempo",high]] as const) {
    const scenario:Tempo={key,label,pace:positive(pace)?pace:null,date:null,points:[],beyond:false};
    // A Friday forecast remains current through its end date. Never project over an already reported period.
    if(!allowed) scenario.reason="Prognosegrunnlaget er ikke tilgjengelig";
    else if(remaining===0) scenario.reason="Kjøpsgrense nådd";
    else if(today===null||actual===null||end===null||actual>today) scenario.reason="Ugyldig prognoseperiode";
    else if(end<today||end<=actual) scenario.reason="Venter på neste ukeprognose";
    else if(!whole(remaining)||remaining<=0||!whole(maximum)||maximum<remaining) scenario.reason="Ugyldig gjenværende mandat";
    else if(pace===0) scenario.reason="Ingen kjøp ved dette tempoet";
    else if(!positive(pace)) scenario.reason="Mangler beregnet uketempo";
    else {
      const weeks=Math.ceil(remaining/pace);
      if(weeks<=104) {
        const final=end+(weeks-1)*7*dayMs;
        scenario.date=iso(final);
        scenario.beyond=limit!==null&&final>limit;
        const purchased=maximum-remaining;
        scenario.points=[{date:iso(actual),shares:purchased},...Array.from({length:weeks},(_,i)=>({date:iso(end+i*7*dayMs),shares:Math.min(maximum,purchased+Math.round((i+1)*pace))}))];
      } else {
        scenario.reason="Estimert varighet over 104 uker";
      }
    }
    result.push(scenario);
  }
  return result;
}
