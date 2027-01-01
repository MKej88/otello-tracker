import { makeScenario, projected, type Point, type ScenarioInputs } from "./navScenarios.ts";

// Excel XML Spreadsheet 2003. Text labels are constants, numeric cells remain editable.
export function scenarioWorkbook(inputs: ScenarioInputs, point: Point, prices: number[], rates: number[]) {
  const nav = makeScenario(inputs, point.bemobiPrice, point.brlNok);
  const estimate = projected(nav, point.discount, inputs.otecPrice);
  const rows = [
    ["OTEC (kr)", inputs.otecPrice], ["Bemobi (BRL)", point.bemobiPrice], ["BRL/NOK", point.brlNok],
    ["Antatt rabatt (%)", point.discount], ["NAV per aksje", nav.navPerShare],
    ["OTEC etter rabatt", estimate?.price], ["Kursendring (%)", estimate?.change],
    [], ["NAV per aksje (kr)"], ["BRL/NOK ↓  Bemobi →", ...prices],
    ...rates.map(r => [r, ...prices.map(p => makeScenario(inputs, p, r).navPerShare)]),
  ];
  const body = rows.map(row => "<Row>" + row.map(v => v == null ? "<Cell/>" :
    `<Cell><Data ss:Type="${typeof v === "number" ? "Number" : "String"}">${v}</Data></Cell>`).join("") + "</Row>").join("");
  return `<?xml version="1.0" encoding="UTF-8"?><?mso-application progid="Excel.Sheet"?>
    <Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
    <Worksheet ss:Name="NAV"><Table><Column ss:Width="155"/>${body}</Table></Worksheet></Workbook>`;
}

export function downloadWorkbook(xml: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([xml], { type: "application/xml" }));
  link.download = "Otello-NAV.xml";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}
