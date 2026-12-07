import { useEffect, useRef, useState } from "react";
import { focusYAxis, focusDateTicks, nearestFocusIndex, type FocusObservation } from "./focusHistoryModel";

const fullDate = (date: string) => date.split("-").reverse().join(".");
const format = (value: number, digits = 2) => value.toLocaleString("nb-NO", {minimumFractionDigits:digits,maximumFractionDigits:digits});
export function FocusHistoryChart({points,unit,label,year}: {points:FocusObservation[];unit:string;label:string;year:number}) {
  const wrapper = useRef<HTMLDivElement>(null);
  const [width,setWidth] = useState(600);
  const [active,setActive] = useState<number|null>(null);
  useEffect(() => {
    const element = wrapper.current;
    if (!element) return;
    const measure = () => setWidth(Math.max(1,Math.floor(element.getBoundingClientRect().width)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const height = width < 420 ? 220 : 250;
  const left = width < 350 ? 53 : 65, right = 12, top = 18, bottom = height-43;
  const plotWidth = Math.max(1,width-left-right);
  const axis = focusYAxis(points);
  const start = Date.parse(points[0].date), end = Date.parse(points[points.length-1].date);
  const x = (date:string) => left+(Date.parse(date)-start)/Math.max(end-start,1)*plotWidth;
  const y = (value:number) => bottom-(value-axis.min)/(axis.max-axis.min)*(bottom-top);
  const coords = points.map(p => ({...p,x:x(p.date),y:y(p.value)}));
  const ticks = focusDateTicks(points[0].date,points[points.length-1].date,width<350?3:width<520?4:5);
  const index = active === null ? coords.length-1 : Math.min(active,coords.length-1);
  const point = coords[index];
  const latest = coords[coords.length-1];
  const longRange = end-start >= 365*86400000;
  return <div className="brazilFocusPlot" ref={wrapper}>
    <div className="brazilFocusReadout numeric" aria-live="polite"><span>{active===null?"Siste måling":"Valgt måling"} · {fullDate(point.date)}</span><strong>{format(point.value)} {unit}</strong></div>
    <svg className="brazilFocusChart" viewBox={`0 0 ${width} ${height}`} width={width} height={height} tabIndex={0}
      role="group" aria-label={label+" – Focus-medianer for "+year+". Bruk venstre og høyre piltast for å velge måling."}
      onPointerMove={e=>{const bounds=e.currentTarget.getBoundingClientRect();setActive(nearestFocusIndex(points,start+((e.clientX-bounds.left)*width/bounds.width-left)/plotWidth*(end-start)));}}
      onPointerDown={e=>{const bounds=e.currentTarget.getBoundingClientRect();setActive(nearestFocusIndex(points,start+((e.clientX-bounds.left)*width/bounds.width-left)/plotWidth*(end-start)));}}
      onPointerLeave={()=>setActive(null)} onBlur={()=>setActive(null)}
      onKeyDown={e=>{if(["ArrowLeft","ArrowRight","Home","End"].includes(e.key)){e.preventDefault();setActive(e.key==="Home"?0:e.key==="End"?coords.length-1:Math.max(0,Math.min(coords.length-1,index+(e.key==="ArrowLeft"?-1:1))));}}}>
      <text className="brazilFocusAxisLabel" x={left} y={11}>{unit==="%"?"Forventning (%)":"Forventning (BRL)"}</text>
      {axis.ticks.map(value=><g className="brazilFocusYTick" key={value}><line className="brazilFocusGridLine" x1={left} x2={width-right} y1={y(value)} y2={y(value)}/><text className="brazilFocusTick" x={left-7} y={y(value)+4} textAnchor="end">{format(value,axis.digits)}</text></g>)}
      {ticks.map((date,i)=><g className="brazilFocusXTick" key={date}><line className="brazilFocusGridLine" x1={x(date)} x2={x(date)} y1={top} y2={bottom}/><text className="brazilFocusTick" x={x(date)} y={bottom+17} textAnchor={i===0?"start":i===ticks.length-1?"end":"middle"}>{longRange?date.slice(0,7).split("-").reverse().join("."):date.slice(5).split("-").reverse().join(".")}</text></g>)}
      <path className="brazilFocusAxisLine" d={`M${left} ${top} V${bottom} H${width-right}`} fill="none"/>
      <polyline className="brazilFocusLine" points={coords.map(p=>p.x+","+p.y).join(" ")} fill="none" vectorEffect="non-scaling-stroke"/>
      <circle className="brazilFocusLatestDot" cx={latest.x} cy={latest.y} r={3.5}/>
      {active!==null&&<g className="brazilFocusCrosshair"><line x1={point.x} x2={point.x} y1={top} y2={bottom}/><line x1={left} x2={width-right} y1={point.y} y2={point.y}/><circle cx={point.x} cy={point.y} r={4}/></g>}
      <text className="brazilFocusAxisLabel" x={left+plotWidth/2} y={height-5} textAnchor="middle">Observasjonsdato</text>
    </svg>
    <small className="brazilDataDate">Pek, trykk eller bruk piltastene for å se en måling.</small>
  </div>;
}
