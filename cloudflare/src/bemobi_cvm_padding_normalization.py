"""Conservative, independently verified CVM padding derivatives for translation only.

The original alternative-route response remains immutable in R2. Both official
routes must have the same PDF prefix. No financial source or NAV is modified.
"""
from __future__ import annotations

import hashlib
import io
import re

from pypdf import PdfReader
from bemobi_7540_normalization import normalize_padding, verify_pair, MAX_PADDING
from bemobi_cvm_rad import filing_identity
from bemobi_cvm_mirror import MAX_PDF
from bemobi_translation_mirror import identity_key, official_urls, validate_listing
from bemobi_verified_mirror import PINNED_Q3_DOCUMENTS

SCHEMA = 2
POLICY = "cvm-identical-prefix-padding-v1"
POLICY_306 = "cvm-identical-prefix-padding-306-v1"
# Verified from both official CVM routes in diagnostic run 46235584977.
DELIVERY_306 = "2026-05-15"
PREFIX_306_SHA256 = "7edb27a07460a637137e16053fcd474efaa31ca96bfd473159ee8acaafa09e75"
PREFIX_306_BYTES = 213166
ORIGINAL_306_BYTES = 424200
CANONICAL_306_BYTES = 424225
PADDING_306_BYTES = 211034


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def key(identity, sha, role):
    if role not in ("original", "processing") or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("Ugyldig normaliseringsnøkkel")
    return identity_key(identity) + "/padding-v1/" + sha + "-" + role + ".pdf"


def reject_signature(raw):
    # Fail closed for interactive forms, signature references or permissions.
    if re.search(rb"/(?:ByteRange|Sig|SubFilter|AcroForm|Perms)(?=[\s/<>\[\]()]|$)", raw):
        raise ValueError("Mulig signatur eller skjema")
    reader = PdfReader(io.BytesIO(raw), strict=True)
    root = reader.trailer["/Root"]
    if any(k in root for k in ("/AcroForm", "/Perms")):
        raise ValueError("Mulig signatur eller skjema")


def _matches_306(original, delivery):
    return (delivery == DELIVERY_306
            and len(original) == ORIGINAL_306_BYTES
            and original.rfind(b"%%EOF") + 5 == PREFIX_306_BYTES
            and digest(original[:PREFIX_306_BYTES]) == PREFIX_306_SHA256)


def processing_copy(original, manifest):
    # A larger limit is never selected from untrusted manifest data alone.
    if manifest.get("policy") == POLICY_306:
        if not _matches_306(original, manifest.get("delivery")):
            raise ValueError("Dokument 306 avviker fra verifisert original")
        return normalize_padding(original, max_padding=PADDING_306_BYTES)
    if manifest.get("policy") != POLICY:
        raise ValueError("Ukjent normaliseringspolicy")
    return normalize_padding(original)


def verify_pair_strict(original, processing, manifest):
    if processing_copy(original, manifest) != processing:
        raise ValueError("Behandlingskopien avviker")
    reject_signature(original)
    reject_signature(processing)
    limit = PADDING_306_BYTES if manifest["policy"] == POLICY_306 else MAX_PADDING
    return verify_pair(original, processing, max_padding=limit)


def build_manifest(identity, delivery, listing, canonical, original):
    validate_listing(listing, identity, delivery)
    if any(filing_identity(spec["url"]) == identity for spec in PINNED_Q3_DOCUMENTS.values()):
        raise ValueError("Fastlåst original kan ikke normaliseres")
    policy = POLICY_306 if _matches_306(original, delivery) else POLICY
    if policy == POLICY_306 and len(canonical) != CANONICAL_306_BYTES:
        raise ValueError("Dokument 306 avviker fra verifisert ordinær kilde")
    policy_context = {"policy": policy, "delivery": delivery}
    processing = processing_copy(original, policy_context)
    eof = canonical.rfind(b"%%EOF")
    if (not 0 < len(canonical) <= MAX_PDF or eof < 0
            or canonical[:eof+5] + b"\n" != processing):
        raise ValueError("Offisielle PDF-prefikser er ikke identiske")
    reject_signature(canonical)
    # Compare canonical pages/text too, without accepting its trailing data.
    from bemobi_7540_normalization import _pdf_fingerprint
    pages, text_sha = verify_pair_strict(original, processing, policy_context)
    if _pdf_fingerprint(canonical) != (pages, text_sha):
        raise ValueError("Ordinær kilde avviker i sideantall eller tekst")
    def record(raw, role):
        sha = digest(raw)
        return {"sha256": sha, "bytes": len(raw), "key": key(identity, sha, role)}
    manifest = {
        "schema": SCHEMA, "policy": policy, "cvm_code": "25500",
        "identity": list(identity), "delivery": delivery, "listing": listing,
        "official_url": official_urls(identity)[1],
        "canonical_url": official_urls(identity)[0],
        "canonical_prefix_sha256": digest(processing),
        "original": record(original,"original"),
        "processing": record(processing,"processing"),
        "pages": pages, "page_text_sha256": text_sha,
    }
    validate_manifest(manifest, identity, delivery)
    return manifest, processing


def validate_manifest(manifest, identity, delivery):
    if (not identity or manifest.get("schema") != SCHEMA or manifest.get("policy") not in (POLICY, POLICY_306)
            or manifest.get("cvm_code") != "25500" or manifest.get("identity") != list(identity)
            or not delivery or manifest.get("delivery") != delivery
            or manifest.get("official_url") != official_urls(identity)[1]
            or manifest.get("canonical_url") != official_urls(identity)[0]):
        raise ValueError("Normaliseringens identitet avviker")
    if any(filing_identity(spec["url"]) == identity for spec in PINNED_Q3_DOCUMENTS.values()):
        raise ValueError("Fastlåst original kan ikke normaliseres")
    validate_listing(manifest["listing"], identity, delivery)
    for role in ("original","processing"):
        artifact = manifest[role]
        if (type(artifact.get("bytes")) is not int or not 0 < artifact["bytes"] <= MAX_PDF
                or artifact.get("key") != key(identity, artifact["sha256"], role)):
            raise ValueError("Ugyldig filmanifest")
    padding = manifest["original"]["bytes"] - manifest["processing"]["bytes"] + 1
    if manifest["policy"] == POLICY_306:
        if (delivery != DELIVERY_306
                or manifest["original"]["bytes"] != ORIGINAL_306_BYTES
                or manifest["processing"]["bytes"] != PREFIX_306_BYTES + 1
                or padding != PADDING_306_BYTES):
            raise ValueError("Ugyldig avgrensning for dokument 306")
    elif not 2048 <= padding <= MAX_PADDING:
        raise ValueError("Ugyldig utfyllingslengde")
    if (manifest["canonical_prefix_sha256"] != manifest["processing"]["sha256"]
            or type(manifest.get("pages")) is not int or not 1 <= manifest["pages"] <= 10
            or not re.fullmatch(r"[a-f0-9]{64}", manifest["page_text_sha256"])):
        raise ValueError("Ugyldig normaliseringsmetadata")
    return manifest


def verify_manifest_pair(manifest, original, processing):
    for role, raw in (("original",original),("processing",processing)):
        spec = manifest[role]
        if len(raw) != spec["bytes"] or digest(raw) != spec["sha256"]:
            raise ValueError("SHA-256 eller størrelse avviker")
    pages, text_sha = verify_pair_strict(original, processing, manifest)
    if (pages, text_sha) != (manifest["pages"], manifest["page_text_sha256"]):
        raise ValueError("Tekstkontroll avviker")
    return processing
