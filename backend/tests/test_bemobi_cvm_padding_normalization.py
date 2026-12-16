import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools"))
from test_bemobi_translation_mirror import fixture, IDENTITY, DELIVERY
from test_bemobi_7540_normalization import sample_pdf
from bemobi_cvm_padding_normalization import build_manifest, validate_manifest, verify_manifest_pair
from bemobi_translation_mirror import manifest_key, official_urls, read_translation_mirror
from bemobi_document_translation import _download_original
from mirror_bemobi_translation_queue import write_local_pair, verify_local_pair


def test_two_official_routes_and_immutable_original(tmp_path):
    core = sample_pdf()
    alternative = core + b"\0"*31167
    canonical = alternative + b"canonical metadata"
    manifest, processing = build_manifest(IDENTITY, DELIVERY, fixture()["listing"], canonical, alternative)
    assert manifest["schema"] == 2
    assert processing == core[:core.rfind(b"%%EOF")+5]+b"\n"
    assert verify_manifest_pair(manifest, alternative, processing) == processing
    write_local_pair(tmp_path, manifest, alternative)
    assert (tmp_path/"original.pdf").read_bytes() == alternative
    assert (tmp_path/"processing.pdf").read_bytes() == processing
    assert len(verify_local_pair(tmp_path,manifest,IDENTITY,DELIVERY)) == 2
    for bad in (alternative+b"not padding", core, alternative.replace(b"%%EOF",b"/ByteRange [0 1 2 3]\n%%EOF")):
        with pytest.raises(ValueError):
            build_manifest(IDENTITY,DELIVERY,fixture()["listing"],canonical,bad)
    with pytest.raises(ValueError):
        build_manifest(IDENTITY,DELIVERY,fixture()["listing"],b"not the same PDF",alternative)
    with pytest.raises(ValueError):
        validate_manifest(manifest,IDENTITY,"2026-11-13")
    with pytest.raises(ValueError):
        verify_manifest_pair(manifest,alternative+b"\0",processing)
    tampered=copy.deepcopy(manifest)
    tampered["canonical_prefix_sha256"]="0"*64
    with pytest.raises(ValueError):
        validate_manifest(tampered,IDENTITY,DELIVERY)


def test_worker_reads_verified_pair_not_padded_direct_response():
    core=sample_pdf()
    raw=core+b"\0"*31167
    manifest,processing=build_manifest(IDENTITY,DELIVERY,fixture()["listing"],raw+b"meta",raw)
    class Bucket:
        async def get(self,key):
            data={manifest_key(IDENTITY):json.dumps(manifest).encode(),
                  manifest["original"]["key"]:raw,
                  manifest["processing"]["key"]:processing}.get(key)
            if data is None:
                return None
            async def read():
                return data
            return SimpleNamespace(size=len(data),arrayBuffer=read)
    url=official_urls(IDENTITY)[0]
    assert asyncio.run(read_translation_mirror(Bucket(),url,delivery=DELIVERY))==processing
    with pytest.raises(ValueError):
        asyncio.run(read_translation_mirror(Bucket(),url,delivery="2026-11-13"))
    async def fetcher(*args,**kwargs):
        return SimpleNamespace(ok=False,status=526)
    assert asyncio.run(_download_original(url,Bucket(),fetcher,delivery=DELIVERY))==processing


def test_306_exception_is_pinned_to_exact_prefix_date_and_size(monkeypatch, tmp_path):
    import hashlib
    import bemobi_cvm_padding_normalization as policy
    core = sample_pdf()
    prefix = core[:core.rfind(b"%%EOF")+5]
    alternative = prefix + b"\0"*211034
    canonical = alternative + b"x"*25
    # Synthetic equivalent of the independently measured production fingerprint.
    monkeypatch.setattr(policy, "PREFIX_306_SHA256", hashlib.sha256(prefix).hexdigest())
    monkeypatch.setattr(policy, "PREFIX_306_BYTES", len(prefix))
    monkeypatch.setattr(policy, "ORIGINAL_306_BYTES", len(alternative))
    monkeypatch.setattr(policy, "CANONICAL_306_BYTES", len(canonical))
    listing = fixture()["listing"]
    listing["d"]["dados"] = listing["d"]["dados"].replace("12/11/2026", "15/05/2026")
    manifest, processing = build_manifest(IDENTITY, policy.DELIVERY_306, listing, canonical, alternative)
    assert manifest["policy"] == policy.POLICY_306
    assert processing == prefix+b"\n"
    write_local_pair(tmp_path, manifest, alternative)
    assert len(verify_local_pair(tmp_path, manifest, IDENTITY, policy.DELIVERY_306)) == 2
    assert (tmp_path/"original.pdf").read_bytes() == alternative
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, DELIVERY, fixture()["listing"], canonical, alternative)
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, policy.DELIVERY_306, listing, canonical+b"x", alternative)
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, policy.DELIVERY_306, listing, canonical, alternative[:-1]+b"x")
    wrong = b"%PDF-1.9"+alternative[8:]
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, policy.DELIVERY_306, listing, wrong+b"x"*25, wrong)
    changed = copy.deepcopy(manifest)
    changed["policy"] = policy.POLICY
    with pytest.raises(ValueError):
        validate_manifest(changed, IDENTITY, policy.DELIVERY_306)
    with pytest.raises(ValueError):
        policy.processing_copy(wrong, manifest)


def test_legacy_fingerprint_restores_cell_boundaries_but_never_changes_content(monkeypatch):
    import bemobi_cvm_padding_normalization as policy

    class Page:
        current = "Valor bruto 100\nData 2026"

        def extract_text(self, visitor_text):
            for cell in ("Valor bruto", " 100", "\n", "Data ", "2026"):
                visitor_text(cell, None, None, None, None)
            return self.current

    page = Page()
    monkeypatch.setattr(policy, "PdfReader", lambda *a, **kw: SimpleNamespace(pages=[page]))
    expected = json.dumps(["Valor bruto\n100\nData \n2026\n"], ensure_ascii=False).encode()
    assert policy._legacy_cell_digest(b"fixture") == policy.digest(expected)
    page.current = "Valor bruto 101\nData 2026"
    with pytest.raises(ValueError):
        policy._legacy_cell_digest(b"fixture")


@pytest.mark.parametrize("form", ["POLICY_306", "POLICY_8624"])
def test_legacy_text_requires_both_exact_digests_and_one_pinned_page(monkeypatch, form):
    import bemobi_cvm_padding_normalization as policy

    raw, processing = b"original", b"processing"
    manifest = {"policy": getattr(policy, form), "pages": 1, "page_text_sha256": "a" * 64}
    for role, data in (("original", raw), ("processing", processing)):
        manifest[role] = {"bytes": len(data), "sha256": policy.digest(data)}
    monkeypatch.setattr(policy, "verify_pair_strict", lambda *args: (1, "b" * 64))
    results = {raw: "a" * 64, processing: "a" * 64}
    monkeypatch.setattr(policy, "_legacy_cell_digest", results.__getitem__)
    assert verify_manifest_pair(manifest, raw, processing) == processing
    for altered in ({"pages": 2}, {"policy": policy.POLICY}, {"page_text_sha256": "c" * 64}):
        with pytest.raises(ValueError):
            verify_manifest_pair({**manifest, **altered}, raw, processing)
    for part in (raw, processing):
        results[part] = "c" * 64
        with pytest.raises(ValueError):
            verify_manifest_pair(manifest, raw, processing)
        results[part] = "a" * 64
    with pytest.raises(ValueError):
        verify_manifest_pair(manifest, b"changed!", processing)


def test_8624_requires_both_exact_metadata_fingerprints(monkeypatch, tmp_path):
    import io
    import hashlib
    from pypdf import PdfReader, PdfWriter
    import bemobi_cvm_padding_normalization as policy

    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(sample_pdf())))
    writer.add_metadata({"/CreationDate": "D:20261113000000Z"})
    out = io.BytesIO()
    writer.write(out)
    prefix = out.getvalue()
    prefix = prefix[:prefix.rfind(b"%%EOF")+5]
    assert prefix.count(b"20261113000000Z") == 1
    canonical_prefix = prefix.replace(b"20261113000000Z", b"20261113000001Z")
    alternative = prefix + b"\0"*96141
    canonical = canonical_prefix + b"\0"*96141 + b"x"*25
    for name, value in {
        "PREFIX_8624_BYTES": len(prefix),
        "ORIGINAL_8624_BYTES": len(alternative),
        "CANONICAL_8624_BYTES": len(canonical),
        "ORIGINAL_8624_PREFIX_SHA256": hashlib.sha256(prefix).hexdigest(),
        "CANONICAL_8624_PREFIX_SHA256": hashlib.sha256(canonical_prefix).hexdigest(),
    }.items():
        monkeypatch.setattr(policy, name, value)
    listing = fixture()["listing"]
    listing["d"]["dados"] = listing["d"]["dados"].replace("12/11/2026", "13/11/2026")
    manifest, processing = build_manifest(IDENTITY, policy.DELIVERY_8624, listing, canonical, alternative)
    assert manifest["policy"] == policy.POLICY_8624
    assert manifest["canonical_prefix_sha256"] == policy.CANONICAL_8624_PREFIX_SHA256
    assert processing == prefix+b"\n"
    write_local_pair(tmp_path, manifest, alternative)
    assert len(verify_local_pair(tmp_path, manifest, IDENTITY, policy.DELIVERY_8624)) == 2
    assert (tmp_path/"original.pdf").read_bytes() == alternative
    assert verify_manifest_pair(manifest, alternative, processing) == processing
    for bad in (canonical.replace(b"20261113000001Z", b"20261113000002Z"), canonical+b"x"):
        with pytest.raises(ValueError):
            build_manifest(IDENTITY, policy.DELIVERY_8624, listing, bad, alternative)
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, policy.DELIVERY_8624, listing, canonical, alternative[:-1]+b"x")
    with pytest.raises(ValueError):
        build_manifest(IDENTITY, DELIVERY, fixture()["listing"], canonical, alternative)
    changed = copy.deepcopy(manifest)
    changed["canonical_prefix_sha256"] = "0"*64
    with pytest.raises(ValueError):
        validate_manifest(changed, IDENTITY, policy.DELIVERY_8624)
    with pytest.raises(ValueError):
        verify_manifest_pair(changed, alternative, processing)
    with pytest.raises(ValueError):
        verify_manifest_pair(manifest, alternative.replace(b"20261113000000Z", b"20261113000003Z"), processing)
