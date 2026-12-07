-- Separate reviewed models; never replace the canonical single-broker annual model.
CREATE TABLE IF NOT EXISTS bemobi_reviewed_broker_models (
    broker TEXT NOT NULL,
    published_date TEXT NOT NULL,
    source_url TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (broker, published_date)
);

INSERT INTO bemobi_reviewed_broker_models (broker, published_date, source_url, payload_json) VALUES
('BTG Pactual', '2026-11-13', 'https://content.btgpactual.com/research/files/file/pt-BR/2026-11-13T162820.771_Bemobi__BMOB3____Resultados_do_3T26.pdf',
 '{"note":"Side 1. Omsetning, EBITDA og nettoresultat er identiske med mai-modellen. Rapportdato er ikke nødvendigvis dato for siste modellrevisjon. Netto gjeld/kontanter utelatt på grunn av tvetydig fortegn.","years":[{"year":2026,"revenue_mbrl":814,"ebitda_mbrl":267,"net_income_mbrl":173,"eps_brl":2.05},{"year":2027,"revenue_mbrl":916,"ebitda_mbrl":308,"net_income_mbrl":189,"eps_brl":2.24}]}'),
('Safra', '2026-09-28', 'https://oespecialista.safra.com.br/bemobi-bmob3-safra-cobertura-compra-pagamentos/',
 '{"note":"Bankens offentlige sammendrag. Omsetning og margin er justert. Kontantkonvertering gjelder operasjonell kontantstrøm før endring i arbeidskapital; over 80 %, ikke et FCF-estimat.","years":[{"year":2026,"adjusted_revenue_mbrl":919,"cash_conversion_floor_pct":80},{"year":2027,"adjusted_revenue_mbrl":1079,"adjusted_ebitda_margin_pct":34.4,"cash_conversion_floor_pct":80}]}');
