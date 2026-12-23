from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cloudflare" / "src"))
import brazil_focus_report as report  # noqa: E402


def _at(line: str, value: str, end: int) -> str:
    start = end - len(value)
    return line.ljust(end)[:start] + value + line[end:]


def _december_layout(*, missing_ipca: bool = False) -> str:
    # Aggregate values from BCB R20251226.pdf. The prior year's Selic cell
    # is blank and the second year's short-window sample is not the aggregate.
    ends = (96, 164, 233, 284)
    header = "Mediana - Agregado"
    for end in ends:
        header = _at(header, "Hoje", end)
    rows = []
    for label, medians, short_window in (
        ("IPCA (%)", ("4,32", "-" if missing_ipca else "4,05", "3,80", "3,50"), "4,06"),
        ("PIB Total (%)", ("2,26", "1,80", "1,80", "2,00"), "1,80"),
        ("Câmbio (R$/US$)", ("5,44", "5,50", "5,50", "5,52"), "5,50"),
        ("Selic (% a.a)", ("-", "12,25", "10,50", "9,75"), "12,13"),
    ):
        line = label
        for index, (median, end) in enumerate(zip(medians, ends, strict=True)):
            # pypdf layout may shift a cell by one character.
            line = _at(line, median, end + (1 if index == 1 else 0))
            if index == 1:
                line = _at(line, short_window, end + 29)
        rows.append(line)
    return "\n".join(["26 de dezembro de 2025", "2025 2026 2027 2028", header, *rows])


def test_rollover_reads_current_and_next_year_not_decembers_first_two_columns():
    as_of_date = "2026-01-01"
    assert report.report_candidates(as_of_date)[0].isoformat() == "2025-12-26"
    result = report.parse_report_text(
        _december_layout(), reference_date="2025-12-26", as_of_date=as_of_date
    )
    assert result["publication_date"] == "2025-12-29"
    assert set(result["values"]["ipca"]) == {"2026", "2027"}
    assert result["values"]["ipca"]["2026"]["median"] == 4.05
    assert result["values"]["ipca"]["2027"]["median"] == 3.8
    assert result["values"]["selic"]["2026"]["median"] == 12.25
    assert result["values"]["selic"]["2027"]["median"] == 10.5


def test_rollover_does_not_use_short_window_when_selected_aggregate_is_missing():
    with pytest.raises(ValueError):
        report.parse_report_text(
            _december_layout(missing_ipca=True),
            reference_date="2025-12-26",
            as_of_date="2026-01-01",
        )


@pytest.mark.parametrize(("day", "current_values", "expected"), [
    ("11", ("-", "5,20", "1,70", "5,60"), (13.00, 5.32, 0.70, 5.50)),
    ("18", ("-", "5,20", "1,69", "5,68"), (12.75, 5.38, 0.60, 5.55)),
])
def test_december_report_keeps_next_year_when_current_selic_is_not_published(day, current_values, expected):
    # Annual Hoje medians in BCB R20261211.pdf / R20261218.pdf.
    # Recreate the positioned table with its dash and distinct short-window sample.
    ends = (96, 164, 233, 284)
    header = "Mediana - Agregado"
    for end in ends:
        header = _at(header, "Hoje", end)
    rows = []
    for label, current, next_value in zip(
        ("Selic (% a.a)", "IPCA (%)", "PIB Total (%)", "Câmbio (R$/US$)"),
        current_values, expected, strict=True
    ):
        line = _at(_at(label, "13,75", ends[0] - 25), current, ends[0])
        line = _at(line, f"{next_value:.2f}".replace(".", ","), ends[1])
        line = _at(line, "99,99", ends[1] + 29)
        for end in ends[2:]:
            line = _at(line, "7,00", end)
        rows.append(line)
    ref = f"2026-12-{day}"
    layout = "\n".join([f"{day} de dezembro de 2026", "2026 2027 2028 2029", header, *rows])
    data = report.parse_report_text(layout, reference_date=ref, as_of_date="2026-12-23")
    assert data["values"]["selic"]["2026"]["median"] is None
    assert data["values"]["selic"]["2026"]["survey_date"] == ref
    assert tuple(data["values"][key]["2027"]["median"] for key in ("selic", "ipca", "gdp", "usd_brl")) == expected
    with pytest.raises(ValueError):
        report.parse_report_text(
            layout.replace(f"{expected[0]:.2f}".replace(".", ","), "     ", 1),
            reference_date=ref, as_of_date="2026-12-23",
        )
