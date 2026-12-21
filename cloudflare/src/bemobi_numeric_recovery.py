"""Bounded deterministic recovery for numeric-rich Bemobi source text.

The model receives only digit-free fragments. Source numeric tokens, line
breaks, whitespace and adjacent punctuation are copied, not regenerated.
No partial result, marker repair, or unbounded retry is permitted.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import deque

from bemobi_financial_rows import _table_response

MAX_SOURCE_CHARS = 4000
BATCH_FIELDS = 16
MAX_CALLS = 24
# Leave four calls for malformed batches while admitting denser source chunks.
MAX_UNIQUE_FRAGMENTS = BATCH_FIELDS * (MAX_CALLS - 4)
# Fixed diagnostics only; never record source fragments or model output.
BATCH_FAILURE_DETAILS = frozenset({
    "response_shape", "invalid_json", "invalid_json_fence", "duplicate_json_key",
    "json_extra_data", "key_mismatch", "missing_keys", "unexpected_keys",
    "fragment_type", "fragment_empty", "fragment_size", "fragment_digit",
    "fragment_line_break", "fragment_reserved_marker", "fragment_nonalpha_edge",
    "retry_budget", "single_field_json", "provider_response",
})
_LINE_BREAKS = r"\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]"

# The IPE annual and quarterly statements wrap some labels differently.
# Match only complete text slots within a recognized income statement.
_INCOME_LABELS = {
    "Receita líquida": "Netto driftsinntekter",
    "Custos dos serviços prestados e": "Kostnader for leverte tjenester og",
    "mercadorias revendidas": "videresolgte varer",
    "Custos dos serviços prestados e mercadorias": "Kostnader for leverte tjenester og varer",
    "revendidas": "solgt videre",
    "Lucro bruto": "Bruttoresultat",
    "Despesas gerais e administrativas": "Generelle kostnader og administrasjonskostnader",
    "Resultado de equivalência patrimonial": "Resultatandel etter egenkapitalmetoden",
    "Outras receitas (despesas) operacionais": "Andre inntekter (kostnader) fra driften",
    "líquidas": "netto",
    "Outras receitas (despesas) operacionais, líquidas": "Andre inntekter (kostnader) fra driften, netto",
    "Lucro operacional": "Driftsresultat",
    "Receitas financeiras": "Finansinntekter",
    "Despesas financeiras": "Finanskostnader",
    "Lucro antes do imposto de renda e da": "Resultat før inntektsskatt og",
    "contribuição social": "sosialavgift på overskudd",
    "Imposto de renda e contribuição social": "Inntektsskatt og sosialavgift på overskudd",
    "Lucro líquido do exercício": "Årsresultat",
    "Lucro líquido do período": "Periodens resultat",
    "Atribuível aos controladores": "Tilordnet morselskapets eiere",
    "Atribuível aos não controladores": "Tilordnet ikke-kontrollerende eierinteresser",
    "Lucro básico por ação": "Ordinært resultat per aksje",
    "Lucro diluído por ação": "Utvannet resultat per aksje",
}

# An envelope identifier is a fixed reference, never a series of words.
_ENVELOPE = r"(?m:^Docusign Envelope ID: [a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}(?=\r?$))"


# Kun faste kategorier; aldri tegn, tekst eller modellrespons i diagnostikken.
EDGE_CLASSES = frozenset({"letter", "mark", "punctuation", "symbol", "separator", "control", "number", "other"})


def edge_class(char):
    if char.isalpha():
        return "letter"
    return {"M": "mark", "P": "punctuation", "S": "symbol", "Z": "separator",
            "C": "control", "N": "number"}.get(unicodedata.category(char)[0], "other")


def _canonical_single_json_edge(value, boundaries):
    """Only remove unambiguous wrapping or source-duplicated punctuation.

    No signs, brackets, digits, units, or arbitrary edge characters are stripped.
    A duplicated suffix must already exist at every occurrence of the fragment.
    The caller revalidates the entire string and reconstructed source.
    """
    if not isinstance(value, str) or len(value) > MAX_SOURCE_CHARS:
        return value
    original = value.strip()
    if not original or re.search(_LINE_BREAKS, original):
        return value
    candidate = unicodedata.normalize("NFC", original)
    # A single pair of ASCII double quotes surrounding a complete value in
    # an already strictly parsed JSON string is a redundant output wrapper.
    if (len(candidate) > 2 and candidate[0] == candidate[-1] == '"'
            and '"' not in candidate[1:-1]):
        candidate = candidate[1:-1]
    # The source slot preserves both its horizontal spacing and punctuation.
    if (candidate and candidate[-1] in ".:,;!?" and boundaries
            and all(suffix.lstrip(" \t\u00a0").startswith(candidate[-1]) for _, suffix in boundaries)):
        candidate = candidate[:-1]
    if not candidate or not candidate[0].isalpha() or not candidate[-1].isalpha():
        return value
    return candidate


async def recover_numeric_text(provider, source, *, value_pattern, row_signature, trace,
                               resumed_fragments=None, save_timeout_progress=None,
                               numeric_batch_fields=None):
    def reject(reason):
        trace["numeric_recovery_rejection"] = reason
        return None

    trace.pop("numeric_recovery_rejection", None)
    trace.pop("numeric_recovery_batch_detail", None)
    trace.pop("numeric_recovery_batch_phase", None)
    trace.pop("numeric_frame_result", None)
    trace.pop("numeric_frame_last_class", None)

    def detail(reason, phase):
        if reason in BATCH_FAILURE_DETAILS:
            trace["numeric_recovery_batch_detail"] = reason
            trace["numeric_recovery_batch_phase"] = phase
    if (not source or len(source) > MAX_SOURCE_CHARS or "ZXQVALUE" in source.upper()
            or not any(ch.isnumeric() for ch in source)):
        return reject("source_ineligible")
    # Kopier også Unicode-tall som brøker, hevede og senkede sifre direkte.
    # Regex \\d dekker bare desimale sifre.
    extra_digits = "".join(sorted({ch for ch in source if ch.isnumeric() and not ch.isdecimal()}))
    digit_pattern = r"\d+" if not extra_digits else r"[\d" + re.escape(extra_digits) + "]+"
    pieces = re.split(
        "(" + _ENVELOPE + "|" + value_pattern.pattern + "|" + digit_pattern + "|" + _LINE_BREAKS + ")",
        source, flags=re.IGNORECASE,
    )
    fields = {}
    by_text = {}
    slots = []
    for index in range(0, len(pieces), 2):
        part = pieces[index]
        letters = [i for i, char in enumerate(part) if char.isalpha()]
        if not letters:
            continue
        start, end = letters[0], letters[-1] + 1
        fragment = part[start:end]
        # Only exact duplicate fragments are reused, within this source chunk.
        key = by_text.get(fragment)
        if key is None:
            key = f"segment_{len(fields)}"
            fields[key] = fragment
            by_text[fragment] = key
        slots.append((index, part[:start], part[end:], key))
    # Rene tall- og symbolblokker trenger ingen AI-behandling.
    if not fields:
        return source
    if len(fields) > MAX_UNIQUE_FRAGMENTS:
        return reject("fragment_limit")
    if any(any(c.isnumeric() for c in fragment) for fragment in fields.values()):
        return reject("source_digit")
    output = {}
    calls = 0

    def clean(value, phase):
        reason = None
        if not isinstance(value, str):
            reason = "fragment_type"
        else:
            value = value.strip()
            # Fragment boundaries are copied from the source. Discard only
            # redundant model sentence punctuation, never signs or digits.
            if numeric_batch_fields is not None and phase != "checkpoint":
                value = value.strip(".,:;!?…“”«»‘’()[]{}\"'").strip()
            if not value:
                reason = "fragment_empty"
            elif len(value) > 4000:
                reason = "fragment_size"
            elif any(ch.isnumeric() for ch in value):
                reason = "fragment_digit"
            elif re.search(_LINE_BREAKS, value) or re.search(r"\\[nrvf]", value):
                # A literal escaped line break is not an actual newline after
                # JSON decoding, but still represents malformed fragment text.
                reason = "fragment_line_break"
            elif "ZXQVALUE" in value.upper() or "QXZ" in value.upper():
                reason = "fragment_reserved_marker"
            elif not value[0].isalpha() or not value[-1].isalpha():
                reason = "fragment_nonalpha_edge"
        if reason:
            detail(reason, phase)
            return None
        return value

    if resumed_fragments is not None:
        if isinstance(resumed_fragments, dict) and set(resumed_fragments) <= fields.keys():
            restored = {key: clean(value, "checkpoint") for key, value in resumed_fragments.items()}
            if all(value is not None for value in restored.values()):
                output.update(restored)
        trace.pop("numeric_recovery_batch_detail", None)
        trace.pop("numeric_recovery_batch_phase", None)

    incremental = numeric_batch_fields is not None
    if incremental and (
        type(numeric_batch_fields) is not int
        or not 1 <= numeric_batch_fields <= BATCH_FIELDS
        or save_timeout_progress is None
    ):
        raise ValueError("incremental numeric recovery requires a bounded batch and checkpoint")
    if incremental and resumed_fragments is not None and not output:
        return reject("invalid_checkpoint")
    persisted = dict(output)

    async def complete(instruction, payload):
        nonlocal persisted
        if incremental and output != persisted:
            await save_timeout_progress(output)
            persisted = dict(output)
        try:
            return await provider.complete(instruction, payload)
        except Exception as exc:
            if (not incremental and save_timeout_progress is not None and output
                    and (isinstance(exc, TimeoutError) or getattr(exc, "category", None) == "timeout")):
                await save_timeout_progress(output)
            raise

    if ({"Receita líquida", "Lucro bruto", "Lucro operacional"} <= by_text.keys()
            and len(row_signature(source)) >= 2):
        for key, fragment in fields.items():
            if fragment in _INCOME_LABELS:
                translated = clean(_INCOME_LABELS[fragment], "batch")
                if translated is None:
                    return reject("invalid_batch")
                output[key] = translated
    items = [(key, text) for key, text in fields.items() if key not in output]
    batch_fields = numeric_batch_fields if incremental else BATCH_FIELDS
    batches = deque(dict(items[i:i + batch_fields]) for i in range(0, len(items), batch_fields))
    while batches:
        if calls >= MAX_CALLS:
            return reject("call_budget")
        batch = batches.popleft()
        calls += 1
        trace["numeric_recovery_calls"] = trace.get("numeric_recovery_calls", 0) + 1
        try:
            raw = await complete(
                "Oversett bare tekstverdiene i dette JSON-objektet til norsk bokmål. "
            "Behold samme nøkler og betydning. Tall og skilletegn utenfor "
            "fragmentene settes tilbake fra originalen automatisk. Ikke legg "
            "til tall, linjeskift, markører, anførselstegn rundt fragmentene "
            "eller annen tekst. Hver verdi må begynne og slutte med en bokstav. "
            "Dette er fragmenter, ikke hele setninger. Ikke avslutt strengverdier med punktum, kolon, "
            "komma, parentes eller annet skilletegn. Eksempel på gyldig strengverdi: \"Netto inntekter\". "
            "Returner nøyaktig ett gyldig JSON-objekt.",
                json.dumps(batch, ensure_ascii=False),
            )
        except Exception as exc:
            if getattr(exc, "category", None) not in {
                "truncated", "request_too_large", "invalid_response", "empty_response",
            }:
                raise
            raw = None
        values, reason, _ = _table_response(raw)
        pending = dict(batch)
        # A well-formed object with a strict subset of the requested keys can
        # retain individually valid fields. Unknown keys or ambiguous JSON
        # invalidate the whole batch. No missing fragment is ever published.
        if reason is not None:
            detail(reason, "batch")
        elif not set(values).issubset(batch):
            detail("unexpected_keys", "batch")
        else:
            if set(values) != set(batch):
                detail("missing_keys", "batch")
            partial = bool(values) and set(values) != set(batch)
            for key, value in values.items():
                cleaned = clean(value, "batch")
                # Bruk samme avgrensede kanttegnskontroll allerede i flerfeltsresponsen.
                # Unngå å splitte eller sende godkjennbare fragmenter tilbake til modellen.
                if (len(batch) > 1 and cleaned is None
                        and trace.get("numeric_recovery_batch_detail") == "fragment_nonalpha_edge"):
                    boundaries = [(prefix, suffix) for _, prefix, suffix, slot_key in slots
                                  if slot_key == key]
                    normalized = _canonical_single_json_edge(value, boundaries)
                    if normalized != value:
                        cleaned = clean(normalized, "batch")
                        if cleaned is not None:
                            trace["numeric_recovery_edge_recovered"] = trace.get("numeric_recovery_edge_recovered", 0) + 1
                if cleaned is not None:
                    output[key] = cleaned
                    pending.pop(key)
                    if partial:
                        trace["numeric_recovery_partial_fields"] = trace.get("numeric_recovery_partial_fields", 0) + 1
        if not pending:
            continue
        if len(pending) == 1:
            if calls + len(batches) + 1 > MAX_CALLS:
                detail("retry_budget", "single_text")
                return reject("invalid_batch")
            key, fragment = next(iter(pending.items()))
            calls += 1
            trace["numeric_recovery_calls"] += 1
            try:
                raw = await complete(
                    "Oversett bare dette ene tekstfragmentet til norsk bokmål. "
                    "Returner kun oversettelsen på én linje, uten tall, "
                    "markører, anførselstegn eller innledende/avsluttende "
                    "skilletegn. Behold betydningen og bruk bokstaver i begge ender.",
                    fragment,
                )
            except Exception as exc:
                if getattr(exc, "category", None) not in {
                    "truncated", "request_too_large", "invalid_response", "empty_response",
                }:
                    raise
                raw = None
            cleaned = clean(raw, "single_text")
            if cleaned is None:
                # Some models wrap a single fragment in punctuation or JSON.
                # Ask for an exact one-field object; never strip or repair output.
                if calls + len(batches) + 1 > MAX_CALLS:
                    detail("retry_budget", "single_json")
                    return reject("invalid_batch")
                calls += 1
                trace["numeric_recovery_calls"] += 1
                try:
                    raw = await complete(
                        "Oversett kun strengverdien til norsk bokmål. Behold nøkkelen. "
                        "Verdien skal begynne og slutte med en bokstav, uten tall, "
                        "linjeskift eller ytre skilletegn. Returner kun ett gyldig JSON-objekt.",
                        json.dumps({key: fragment}, ensure_ascii=False),
                    )
                except Exception as exc:
                    if getattr(exc, "category", None) not in {
                        "truncated", "request_too_large", "invalid_response", "empty_response",
                    }:
                        raise
                    raw = None
                values, reason, _ = _table_response(raw)
                if reason is not None or set(values) != {key}:
                    detail(reason or "key_mismatch", "single_json")
                    return reject("invalid_batch")
                cleaned = clean(values[key], "single_json")
                if (cleaned is None and trace.get("numeric_recovery_batch_detail")
                        == "fragment_nonalpha_edge"):
                    boundaries = [(prefix, suffix) for _, prefix, suffix, slot_key in slots
                                  if slot_key == key]
                    normalized = _canonical_single_json_edge(values[key], boundaries)
                    if normalized != values[key]:
                        cleaned = clean(normalized, "single_json")
                        if cleaned is not None:
                            trace["numeric_recovery_edge_recovered"] = trace.get("numeric_recovery_edge_recovered", 0) + 1
                # A persistent trailing punctuation error merits one explicit
                # format-only retry, not silent removal of non-source characters.
                # Send the original digit-free fragment, never the rejected text.
                if (cleaned is None
                        and trace.get("numeric_recovery_batch_detail") == "fragment_nonalpha_edge"
                        and isinstance(values[key], str) and values[key].strip()
                        and edge_class(values[key].strip()[0]) == "letter"
                        and edge_class(values[key].strip()[-1]) == "punctuation"
                        and calls + len(batches) + 1 <= MAX_CALLS):
                    calls += 1
                    trace["numeric_recovery_calls"] += 1
                    try:
                        raw = await complete(
                            "Oversett det opprinnelige tekstfragmentet til norsk bokmål. "
                            "Fragmentet er en del av en tabell eller setning, ikke en hel setning. "
                            "Behold alle ord og betydningen, også negasjoner, valutaord og enheter. "
                            "Ikke legg til et avsluttende punktum, kolon, komma, parentes, "
                            "anførselstegn eller annet skilletegn. Kildens skilletegn settes tilbake separat. "
                            "Eksempel på gyldig strengverdi: \"Netto inntekter\". "
                            "Siste tegn INNE i strengverdien skal være en bokstav. "
                            "Returner nøyaktig ett JSON-objekt med samme nøkkel.",
                            json.dumps({key: fragment}, ensure_ascii=False),
                        )
                    except Exception as exc:
                        if getattr(exc, "category", None) not in {
                            "truncated", "request_too_large", "invalid_response", "empty_response",
                        }:
                            raise
                        raw = None
                    retry_values, reason, _ = _table_response(raw)
                    if reason is not None or set(retry_values) != {key}:
                        detail(reason or "key_mismatch", "single_json")
                        return reject("invalid_batch")
                    values = retry_values
                    cleaned = clean(values[key], "single_json")
                    # Også siste svar må gjennom samme strenge normalisering.
                    # Etter eksplisitt formatforsøk kan ett rent setningspunktum
                    # fjernes: kildens egen tegnsetting eies av de urørte slottene.
                    # Ikke fjern andre ikke-redundante tegn, parenteser eller fortegn.
                    if (cleaned is None and trace.get("numeric_recovery_batch_detail")
                            == "fragment_nonalpha_edge"):
                        candidate = _canonical_single_json_edge(values[key], boundaries)
                        if isinstance(candidate, str):
                            candidate = candidate.strip()
                            if (len(candidate) > 1 and candidate[0].isalpha()
                                    and candidate.endswith(".") and candidate[-2].isalpha()):
                                candidate = candidate[:-1]
                            cleaned = clean(candidate, "single_json")
                            if cleaned is not None:
                                trace["numeric_recovery_edge_recovered"] = trace.get("numeric_recovery_edge_recovered", 0) + 1
                # A distinct response envelope avoids the model's tendency to
                # treat a bare fragment as a complete sentence. Require the
                # exact protocol suffix before checking the extracted fragment.
                # All fragment and reconstructed financial-row checks still apply.
                if (cleaned is None
                        and trace.get("numeric_recovery_batch_detail") == "fragment_nonalpha_edge"
                        and isinstance(values[key], str) and values[key].strip()
                        and edge_class(values[key].strip()[0]) == "letter"
                        and edge_class(values[key].strip()[-1]) == "punctuation"
                        and calls + len(batches) + 1 <= MAX_CALLS):
                    calls += 1
                    trace["numeric_recovery_calls"] += 1
                    try:
                        raw = await complete(
                            "Oversett bare strengverdien til norsk bokmål. "
                            "Behold alle ord, betydning og negasjoner. Avslutt verdien "
                            "med et mellomrom og den faste markøren QXZ. "
                            "Umiddelbart før mellomrommet skal det stå en bokstav, "
                            "ikke tegnsetting. Eksempel: \"Netto inntekter QXZ\". "
                            "Returner kun ett JSON-objekt med samme nøkkel.",
                            json.dumps({key: fragment}, ensure_ascii=False),
                        )
                    except Exception as exc:
                        if getattr(exc, "category", None) not in {
                            "truncated", "request_too_large", "invalid_response", "empty_response",
                        }:
                            raise
                        raw = None
                    framed, reason, _ = _table_response(raw)
                    trace.pop("numeric_frame_last_class", None)
                    trace["numeric_frame_result"] = (
                        "parse_rejected" if reason is not None else
                        "key_mismatch" if set(framed) != {key} else "marker_rejected"
                    )
                    if reason is None and set(framed) == {key}:
                        framed_value = framed[key]
                        if (isinstance(framed_value, str)
                                and framed_value.endswith(" QXZ")
                                and framed_value.count("QXZ") == 1):
                            fragment_value = framed_value[:-4]
                            trace["numeric_frame_result"] = "fragment_rejected"
                            if fragment_value.strip():
                                trace["numeric_frame_last_class"] = edge_class(fragment_value.strip()[-1])
                            cleaned = clean(fragment_value, "single_json")
                            if (cleaned is None
                                    and trace.get("numeric_recovery_batch_detail") == "fragment_nonalpha_edge"):
                                # Same strict normalization as the unframed JSON path:
                                # never discard a suffix not already copied from the source.
                                normalized = _canonical_single_json_edge(fragment_value, boundaries)
                                if normalized != fragment_value:
                                    cleaned = clean(normalized, "single_json")
                            if cleaned is not None:
                                trace["numeric_frame_result"] = "accepted"
                                trace["numeric_recovery_edge_recovered"] = trace.get("numeric_recovery_edge_recovered", 0) + 1
                if cleaned is None:
                    if (trace.get("numeric_recovery_batch_detail") == "fragment_nonalpha_edge"
                            and isinstance(values[key], str) and values[key].strip()):
                        value = values[key].strip()
                        trace["numeric_edge_first_class"] = edge_class(value[0])
                        trace["numeric_edge_last_class"] = edge_class(value[-1])
                    return reject("invalid_batch")
            output[key] = cleaned
            continue
        if calls + len(batches) + 2 > MAX_CALLS:
            detail("retry_budget", "split")
            return reject("invalid_batch")
        entries = list(pending.items())
        middle = len(entries) // 2
        batches.appendleft(dict(entries[middle:]))
        batches.appendleft(dict(entries[:middle]))
    if set(output) != set(fields):
        return reject("incomplete")
    for index, prefix, suffix, key in slots:
        pieces[index] = prefix + output[key] + suffix
    result = "".join(pieces)
    # Check exact occurrence order, per-line grouping, and signed table cells.
    if ([value_pattern.findall(line) for line in source.splitlines()]
            != [value_pattern.findall(line) for line in result.splitlines()]
            or [ch for ch in source if ch.isnumeric()] != [ch for ch in result if ch.isnumeric()]
            or row_signature(source) != row_signature(result)):
        return reject("reconstruction_mismatch")
    trace.pop("numeric_recovery_batch_detail", None)
    trace.pop("numeric_recovery_batch_phase", None)
    return result
