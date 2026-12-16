import { useId } from "react";
import { buybackDate, type BuybackProgressPoint, type Tempo } from "./buybackAnalysisModel";
const num=(n:number,d=0)=>n.toLocaleString("nb-NO",{maximumFractionDigits:d,minimumFractionDigits:d});
const day=(s:string)=>s.split("-").reverse().join(".");
export function BuybackProgressChart({points,maximum,tempos,deadline}:{
  points:BuybackProgressPoint[];maximum:number|null;tempos:Tempo[];deadline?:string|null;
}) {
  const titleId=useId(), descId=useId();
  if(!points.length||maximum===null||maximum<=0) return <p className="accuracyNote">Mangler sammenhengende, avstemt akkumulert kjøpshistorikk. Ingen graf beregnes fra modelltestens uker.</p>;
  const projections=tempos.filter(t=>t.points.length>1);
  const first=buybackDate(points[0].date)!;
  const last=Math.max(first+86400000,buybackDate(points.at(-1)!.date)!,...projections.map(t=>buybackDate(t.date)!));
  const x=(d:string)=>57+(buybackDate(d)!-first)/(last-first)*633;
  const y=(n:number)=>228-n/maximum*196;
  const line=(rows:BuybackProgressPoint[])=>rows.map(p=>x(p.date).toFixed(1)+","+y(p.shares).toFixed(1)).join(" ");
  const slow=projections.find(t=>t.key==="slow"),fast=projections.find(t=>t.key==="fast");
  const base=projections.find(t=>t.key==="base");
  const boundary=buybackDate(deadline);
  const labels=Array.from({length:5},(_,i)=>new Date(first+(last-first)*i/4).toISOString().slice(0,10));
  return <div className="buybackProgressChart">
    <svg viewBox="0 0 720 270" role="img" aria-labelledby={titleId+" "+descId}>
      <title id={titleId}>Akkumulert tilbakekjøp{projections.length > 0 && " og betinget kjøpstempo"}</title>
      <desc id={descId}>{num(points.at(-1)!.shares)} av {num(maximum)} aksjer rapportert per {day(points.at(-1)!.date)}.{projections.length > 0 && " Prognoselinjer er scenarioer, ikke bekreftede kjøp."}</desc>
      {[0,.25,.5,.75,1].map(p=><g key={p}><line className="buybackGraphGrid" x1="57" x2="690" y1={y(p*maximum)} y2={y(p*maximum)}/><text x="50" y={y(p*maximum)+4} textAnchor="end">{num(p*maximum/1e6,2)}m</text></g>)}
      <line className="buybackGraphLimit" x1="57" x2="690" y1={y(maximum)} y2={y(maximum)}/>
      {boundary!==null&&boundary>=first&&boundary<=last&&<line className="buybackGraphDeadline" x1={x(deadline!)} x2={x(deadline!)} y1="32" y2="228"/>}
      {slow&&fast&&<polygon className="buybackGraphBand" points={line(fast.points)+" "+line([...slow.points].reverse())}/>}
      {points.length>1?<polyline className="buybackGraphActual" points={line(points)}/>:<circle className="buybackGraphActualDot" cx={x(points[0].date)} cy={y(points[0].shares)} r="4"/>}
      {slow&&<polyline className="buybackGraphForecast" opacity="0.45" points={line(slow.points)}/>}
      {fast&&<polyline className="buybackGraphForecast" opacity="0.65" points={line(fast.points)}/>}
      {base&&<polyline className="buybackGraphForecast" points={line(base.points)}/>}
      <circle className="buybackGraphActualDot" cx={x(points.at(-1)!.date)} cy={y(points.at(-1)!.shares)} r="4"/>
      {labels.map((d,i)=><text key={i} x={57+633*i/4} y="250" textAnchor={i===0?"start":i===4?"end":"middle"} className={i%2?"buybackMinorTick":undefined}>{day(d)}</text>)}
    </svg>
    <div className="buybackGraphLegend"><span className="actual">Rapporterte kjøp</span><span className="limit">Maksimalt antall</span>{base&&<span className="forecast">Betinget normaltempo</span>}{(slow||fast)&&<span className="band">{slow&&fast?"Lavt–høyt tempo":slow?"Lavt tempo":"Høyt tempo"}</span>}{boundary!==null&&boundary>=first&&boundary<=last&&<span className="deadline">Mandatslutt</span>}</div>
  </div>;
}
