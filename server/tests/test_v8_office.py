import io
import re
import shutil
import subprocess
import zipfile

import openpyxl
import pytest
from fastapi import HTTPException
from pypdf import PdfReader

from .test_v2 import _mk_agent, client, mkjob, pdf_pages, up  # noqa: F401  (sets env first)
from app import config, convert, db, officeprep  # noqa: E402


def make_xlsx(path, wide=False):
    wb = openpyxl.Workbook()
    a = wb.active
    a.title = "Doanh thu"
    a.append(["Tháng", "Tiền"])
    a.append([1, 100])
    if wide:
        for i in range(1, 40):
            a.cell(row=1, column=i + 2, value=f"cột {i}")
            a.column_dimensions[openpyxl.utils.get_column_letter(i + 2)].width = 12
    b = wb.create_sheet("Ẩn")
    b.append(["x"])
    b.sheet_state = "hidden"
    wb.create_sheet("Trống")
    c = wb.create_sheet("Chi phí")
    c.append(["a", "b"])
    wb.save(path)
    return path


def xlsx_bytes(tmp_path, **kw):
    return make_xlsx(tmp_path / "t.xlsx", **kw).read_bytes()


@pytest.fixture
def fake_soffice(monkeypatch):
    calls = []

    def fake(src, fmt, out):
        calls.append((src.name, fmt))
        if fmt == "pdf":
            out.write_bytes(pdf_pages(len(calls) + 1))  # page count differs per conversion
        else:
            shutil.copyfile(src, out)
    monkeypatch.setattr(convert, "soffice_convert", fake)
    monkeypatch.setattr(convert, "_office_to_pdf", lambda src, out, spp=False: out.write_bytes(pdf_pages(2)))
    monkeypatch.setattr(config, "SOFFICE", "/fake/soffice")
    return calls


def test_prepare_applies_page_setup_and_hides(tmp_path):
    src = make_xlsx(tmp_path / "a.xlsx", wide=True)
    out = tmp_path / "o.xlsx"
    officeprep.prepare_xlsx(src, out, ["Doanh thu", "Chi phí"], "fit_width")
    wb = openpyxl.load_workbook(out)
    d, hid, empty, c = wb["Doanh thu"], wb["Ẩn"], wb["Trống"], wb["Chi phí"]
    assert d.sheet_properties.pageSetUpPr.fitToPage
    assert (d.page_setup.fitToWidth, d.page_setup.fitToHeight) == (1, 0)
    assert d.page_setup.orientation == "landscape" and c.page_setup.orientation == "portrait"
    assert hid.sheet_state == "hidden" and empty.sheet_state == "hidden" and c.sheet_state == "visible"
    officeprep.prepare_xlsx(src, out, ["Chi phí"], "one_page")
    wb = openpyxl.load_workbook(out)
    assert wb["Chi phí"].page_setup.fitToHeight == 1 and wb["Doanh thu"].sheet_state == "hidden"
    assert wb.active.title == "Chi phí"
    officeprep.prepare_xlsx(src, out, ["Doanh thu"], "actual")
    d = openpyxl.load_workbook(out)["Doanh thu"]
    assert not d.sheet_properties.pageSetUpPr.fitToPage and d.page_setup.scale == 100


def test_prepare_rejects_bad_input(tmp_path):
    src = make_xlsx(tmp_path / "a.xlsx")
    for sel, sc in (([], "fit_width"), (["Nope"], "fit_width"), (["Chi phí"], "weird")):
        with pytest.raises(Exception) as e:
            officeprep.prepare_xlsx(src, tmp_path / "o.xlsx", sel, sc)
        assert e.value.status_code == 400


def test_inspect_and_default_selection(tmp_path):
    sheets = officeprep.inspect_workbook(make_xlsx(tmp_path / "a.xlsx"))
    by = {s["name"]: s for s in sheets}
    assert by["Doanh thu"]["rows"] == 2 and by["Doanh thu"]["cols"] == 2
    assert by["Ẩn"]["hidden"] and by["Trống"]["empty"]
    assert officeprep.default_selection(sheets) == ["Doanh thu", "Chi phí"]


def test_csv_to_xlsx(tmp_path):
    src = tmp_path / "d.csv"
    src.write_text("Tên;Số điện thoại\nAn;0912345678\nBình với tên dài hơn nhiều;0987\n", encoding="utf-8")
    out = tmp_path / "d.xlsx"
    officeprep.csv_to_xlsx(src, out)
    ws = openpyxl.load_workbook(out).active
    assert ws["B2"].value == "0912345678" and ws["A3"].value.startswith("Bình")  # leading zero kept
    assert ws.column_dimensions["A"].width > ws.column_dimensions["B"].width - 5 and ws.column_dimensions["A"].width >= 20


def test_zip_bomb_and_password_rejected(tmp_path, monkeypatch):
    bomb = tmp_path / "b.xlsx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/big.xml", b"0" * (3 << 20))
    monkeypatch.setattr(officeprep, "MAX_RATIO", 100)
    with pytest.raises(Exception) as e:
        officeprep.precheck(bomb, ".xlsx")
    assert e.value.status_code == 400 and "quá lớn" in e.value.detail
    monkeypatch.setattr(officeprep, "MAX_RATIO", 10 ** 9)
    monkeypatch.setattr(officeprep, "MAX_UNZIPPED", 1 << 20)
    with pytest.raises(Exception) as e:
        officeprep.precheck(bomb, ".xlsx")
    assert "quá lớn" in e.value.detail
    enc = tmp_path / "e.xlsx"
    enc.write_bytes(officeprep.OLE_MAGIC + b"\0" * 100)
    with pytest.raises(Exception) as e:
        officeprep.precheck(enc, ".xlsx")
    assert e.value.detail == "File Excel có mật khẩu — không in được"
    enc2 = tmp_path / "e.docx"
    enc2.write_bytes(officeprep.OLE_MAGIC + b"\0" * 100)
    with pytest.raises(Exception) as e:
        officeprep.precheck(enc2, ".docx")
    assert "Word" in e.value.detail


def test_api_shape_rerender_and_cache(client, tmp_path, fake_soffice):
    c = client
    r = up(c, xlsx_bytes(tmp_path), "s.xlsx")
    assert r.status_code == 200, r.text
    u = r.json()["upload"]
    o = u["office"]
    assert o["kind"] == "spreadsheet" and o["scaling"] == "fit_width"
    assert o["selected"] == ["Doanh thu", "Chi phí"]
    assert {s["name"] for s in o["sheets"]} == {"Doanh thu", "Ẩn", "Trống", "Chi phí"}
    assert u["pages"] == 2  # 1st fake conversion
    n_pdf = lambda: len([x for x in fake_soffice if x[1] == "pdf"])
    base = n_pdf()
    r2 = c.post(f"/api/uploads/{u['id']}/office", json={"sheets": ["Chi phí"], "scaling": "one_page"})
    assert r2.status_code == 200, r2.text
    u2 = r2.json()["upload"]
    assert u2["office"]["selected"] == ["Chi phí"] and u2["office"]["scaling"] == "one_page"
    assert n_pdf() == base + 1 and u2["pages"] != u["pages"]
    # same options again: cached derived pdf, no new conversion
    c.post(f"/api/uploads/{u['id']}/office", json={"sheets": ["Chi phí"], "scaling": "one_page"})
    assert n_pdf() == base + 1
    # back to the original option set: cached too
    r3 = c.post(f"/api/uploads/{u['id']}/office", json={"scaling": "fit_width", "sheets": ["Doanh thu", "Chi phí"]})
    assert r3.json()["upload"]["pages"] == u["pages"] and n_pdf() == base + 1
    assert c.get(f"/api/uploads/{u['id']}").json()["upload"]["office"]["selected"] == ["Doanh thu", "Chi phí"]
    assert len(PdfReader(io.BytesIO(c.get(f"/api/uploads/{u['id']}/pdf").content)).pages) == u["pages"]
    for body in ({"sheets": []}, {"sheets": ["Nope"]}, {"scaling": "x"}):
        assert c.post(f"/api/uploads/{u['id']}/office", json=body).status_code == 400
    c.delete(f"/api/uploads/{u['id']}")
    assert not list(config.UPLOADS_DIR.glob(f"{u['id']}*"))


def test_office_endpoint_rejects_non_spreadsheet(client, fake_soffice):
    u = up(client, b"hello", "d.docx") if False else up(client, pdf_pages(2)).json()["upload"]
    assert u["office"] is None
    assert client.post(f"/api/uploads/{u['id']}/office", json={}).status_code == 400


def test_password_xlsx_upload_message(client, tmp_path, fake_soffice):
    r = up(client, officeprep.OLE_MAGIC + b"\0" * 64, "x.xlsx")
    assert r.status_code == 400 and r.json()["detail"] == "File Excel có mật khẩu — không in được"


def test_derived_hash_stable():
    h = officeprep.options_hash
    assert h(["a", "b"], "fit_width") == h(["b", "a"], "fit_width")
    assert h(["a"], "fit_width") != h(["a"], "actual") != h(["a", "b"], "actual")


def test_presentation_nup_page_count(client, fake_soffice):
    c = client
    aid, _, _ = _mk_agent(c)
    u = up(c, pdf_pages(8, 400, 300)).json()["upload"]
    for per, expect in ((1, 8), (2, 4), (4, 2), (6, 2)):
        r = mkjob(c, u["id"], aid, pages_per_sheet=per)
        assert r.status_code == 200, r.text
        assert r.json()["job"]["pages"] == expect


@pytest.mark.skipif(not config.SOFFICE, reason="LibreOffice not installed")
def test_real_conversion_sheet_selection(client, tmp_path):
    c = client
    u = up(c, xlsx_bytes(tmp_path, wide=True), "r.xlsx").json()["upload"]
    assert u["pages"] >= 1 and u["office"]["selected"] == ["Doanh thu", "Chi phí"]
    full = u["pages"]
    r = c.post(f"/api/uploads/{u['id']}/office", json={"sheets": ["Chi phí"], "scaling": "one_page"})
    assert r.status_code == 200 and r.json()["upload"]["pages"] == 1 <= full
    # csv through the same pipeline
    x = up(c, b"a,b\n1,2\n", "s.csv").json()["upload"]
    assert x["office"]["kind"] == "spreadsheet" and x["pages"] == 1


def _xlsx_with_entries(path, *names):
    shutil.copyfile(make_xlsx(path), path.with_name("base.xlsx"))
    with zipfile.ZipFile(path.with_name("base.xlsx")) as zin, zipfile.ZipFile(path, "w") as zout:
        for i in zin.infolist():
            zout.writestr(i, zin.read(i.filename))
        for n in names:
            zout.writestr(n, b"x")
    return path


def test_has_drawings_detection(tmp_path):
    assert officeprep.has_drawings(make_xlsx(tmp_path / "plain.xlsx")) is False
    for n in ("xl/charts/chart1.xml", "xl/drawings/drawing1.xml", "xl/media/image1.png"):
        assert officeprep.has_drawings(_xlsx_with_entries(tmp_path / "d.xlsx", n)) is True


def test_original_scaling_bypasses_openpyxl(client, tmp_path, fake_soffice, monkeypatch):
    called = []
    monkeypatch.setattr(officeprep, "prepare_xlsx", lambda *a, **k: called.append(a))
    data = _xlsx_with_entries(tmp_path / "c.xlsx", "xl/charts/chart1.xml").read_bytes()
    r = up(client, data, "c.xlsx")
    assert r.status_code == 200, r.text
    u = r.json()["upload"]
    assert u["office"]["has_drawings"] is True and u["office"]["scaling"] == "original"
    assert called == []
    r2 = client.post(f"/api/uploads/{u['id']}/office", json={"scaling": "fit_width", "sheets": ["Chi phí"]})
    assert r2.status_code == 200 and len(called) == 1
    r3 = client.post(f"/api/uploads/{u['id']}/office", json={"scaling": "original"})
    assert r3.status_code == 200, r3.text
    assert r3.json()["upload"]["office"]["scaling"] == "original" and len(called) == 1


def test_default_fit_width_without_drawings(client, tmp_path, fake_soffice):
    o = up(client, xlsx_bytes(tmp_path), "p.xlsx").json()["upload"]["office"]
    assert o["has_drawings"] is False and o["scaling"] == "fit_width"


def test_csv_formulas_stored_as_text(tmp_path):
    src = tmp_path / "f.csv"
    src.write_text('a,b\n"=WEBSERVICE(""http://127.0.0.1:1/x"")",+1+1\n=1+1,@SUM(1)\n-2+3,"=cmd|\' /C calc\'!A0"\n', encoding="utf-8")
    out = tmp_path / "f.xlsx"
    officeprep.csv_to_xlsx(src, out)
    ws = openpyxl.load_workbook(out).active
    cells = [c for row in ws.iter_rows() for c in row if c.value is not None]
    assert len(cells) >= 8
    assert all(c.data_type != "f" for c in cells)
    assert ws["A2"].value.startswith("=WEBSERVICE") and ws["A3"].value == "=1+1"
    with zipfile.ZipFile(out) as z:
        assert b"<f>" not in z.read("xl/worksheets/sheet1.xml")


def test_prepare_drops_formulas_keeps_cached_values(tmp_path):
    src = tmp_path / "c.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["A2"] = 5
    wb.save(src)
    out = tmp_path / "o.xlsx"
    officeprep.prepare_xlsx(src, out, [wb.active.title], "fit_width")
    ws = openpyxl.load_workbook(out).active
    assert ws["A1"].value is None and ws["A2"].value == 5  # no cached value -> empty; never a formula
    assert all(c.data_type != "f" for row in ws.iter_rows() for c in row)


def test_worker_memory_limit_and_timeout(tmp_path, monkeypatch):
    from fastapi import HTTPException
    src = tmp_path / "ok.xlsx"
    make_xlsx(src)
    monkeypatch.setattr(officeprep, "WORKER_MEM_MB", 20)  # python+openpyxl cannot even import in 20 MB of address space
    with pytest.raises(HTTPException) as e:
        officeprep.inspect_workbook(src)
    assert e.value.status_code == 400
    monkeypatch.setattr(officeprep, "WORKER_MEM_MB", 1536)
    assert officeprep.inspect_workbook(src)
    with pytest.raises(HTTPException):
        officeprep.run_worker("inspect", src, timeout=0.01)


def test_huge_sheet_falls_back_to_original(client, tmp_path, fake_soffice, monkeypatch):
    monkeypatch.setattr(officeprep, "MAX_CELLS", 10)
    p = tmp_path / "big.xlsx"
    wb = openpyxl.Workbook()
    for r in range(1, 6):
        for c in range(1, 6):
            wb.active.cell(row=r, column=c, value=r * c)
    wb.save(p)
    out = tmp_path / "o.pdf"
    meta = officeprep._ingest_sync(p, ".xlsx", out, "bigup", False)
    assert meta["scaling"] == "original" and meta["note"]
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        officeprep._render_derived("bigup", meta["selected"], "fit_width", tmp_path / "x.pdf")


def test_csv_over_cap_falls_back(tmp_path, monkeypatch):
    import app.officexlsx as w
    monkeypatch.setattr(w, "MAX_CSV_CELLS", 5)
    src = tmp_path / "b.csv"
    src.write_text("1,2,3\n4,5,6\n")
    from app import officexlsx
    with pytest.raises(officexlsx.CsvTooBig):
        officexlsx.MAX_CSV_CELLS = 5
        officexlsx.csv_to_xlsx(src, tmp_path / "c.xlsx")


def test_strip_external_links(tmp_path):
    p = tmp_path / "d.docx"
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="a" Type="x/image" Target="http://127.0.0.1:1/i.png" TargetMode="External"/>'
            '<Relationship Id="b" Type="x/hyperlink" Target="http://example.com" TargetMode="External"/>'
            '<Relationship Id="c" Type="x/image" Target="media/i.png"/></Relationships>')
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", "<d/>")
        z.writestr("word/_rels/document.xml.rels", rels)
    officeprep.strip_external_links(p, ".docx")
    with zipfile.ZipFile(p) as z:
        r = z.read("word/_rels/document.xml.rels").decode()
        assert z.read("word/document.xml") == b"<d/>"
    assert "127.0.0.1" not in r and "example.com" in r and "media/i.png" in r


def test_net_isolation_detect_is_cached():
    a = convert.net_isolation()
    assert convert.net_isolation() is a and isinstance(a, list)


def _xlsx_with_external_link(tmp_path):
    base = make_xlsx(tmp_path / "base.xlsx")
    out = tmp_path / "ext.xlsx"
    ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    with zipfile.ZipFile(base) as zi, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for n in zi.namelist():
            d = zi.read(n)
            if n == "[Content_Types].xml":
                d = d.replace(b"</Types>", b'<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/></Types>')
            elif n == "xl/workbook.xml":
                d = re.sub(rb"(</sheets>)", rb'\1<externalReferences><externalReference r:id="rId99"/></externalReferences>', d, count=1)
                if b'xmlns:r=' not in d:
                    d = d.replace(b"<workbook ", b'<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ', 1)
            elif n == "xl/_rels/workbook.xml.rels":
                d = d.replace(b"</Relationships>", f'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink" Target="externalLinks/externalLink1.xml"/></Relationships>'.encode())
            zo.writestr(n, d)
        zo.writestr("xl/externalLinks/externalLink1.xml",
                    '<?xml version="1.0"?><externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><externalBook r:id="rId1">'
                    '<sheetNames><sheetName val="S"/></sheetNames></externalBook></externalLink>')
        zo.writestr("xl/externalLinks/_rels/externalLink1.xml.rels",
                    f'<?xml version="1.0"?><Relationships xmlns="{ns}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLinkPath" Target="file:///etc/secret.xlsx" TargetMode="External"/></Relationships>')
    return out


def test_external_link_xlsx_survives_stripping(client, tmp_path, fake_soffice):
    p = _xlsx_with_external_link(tmp_path)
    openpyxl.load_workbook(p)  # the fixture itself is valid
    r = up(client, p.read_bytes(), "e.xlsx")
    assert r.status_code == 200, r.text
    assert r.json()["upload"]["office"]["sheets"]
    q = tmp_path / "q.xlsx"
    q.write_bytes(p.read_bytes())
    officeprep.strip_external_links(q, ".xlsx")
    with zipfile.ZipFile(q) as z:
        rel = z.read("xl/externalLinks/_rels/externalLink1.xml.rels").decode()
    assert "file:" not in rel and "External" not in rel and 'Id="rId1"' in rel
    openpyxl.load_workbook(q)


def test_openpyxl_failure_falls_back_to_plain_conversion(client, tmp_path, fake_soffice, monkeypatch):
    def boom(*a, **k):
        raise HTTPException(400, officeprep.BAD_XLSX)
    monkeypatch.setattr(officeprep, "inspect_raw", boom)
    r = up(client, xlsx_bytes(tmp_path), "f.xlsx")
    assert r.status_code == 200 and r.json()["upload"]["office"]["note"].startswith("Không đọc được danh sách sheet")


SVG_EVIL = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
            b'<image href="file:///etc/passwd"/><use xlink:href="http://x/y.svg#a"/><use xlink:href="#ok"/>'
            b'<image href="data:image/png;base64,AAAA"/><rect style="fill:url(file:///x);stroke:url(#g)"/></svg>')


def test_svg_in_package_loses_external_refs(tmp_path):
    for ext, media in ((".docx", "word/media/a.svg"), (".odt", "Pictures/a.svg"), (".pptx", "ppt/media/z.png")):
        p = tmp_path / f"s{ext}"
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            if ext == ".odt":
                z.writestr("mimetype", "application/vnd.oasis.opendocument.text", zipfile.ZIP_STORED)
            z.writestr(media, SVG_EVIL)  # .png name but SVG content is cleaned too
        officeprep.strip_external_links(p, ext)
        with zipfile.ZipFile(p) as z:
            d = z.read(media)
        assert b"file:" not in d and b"http://x" not in d and b'href="#ok"' in d and b"data:image/png" in d and b"url(#g)" in d
    q = tmp_path / "e.docx"
    with zipfile.ZipFile(q, "w") as z:
        z.writestr("word/media/e.svg", b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>')
    officeprep.strip_external_links(q, ".docx")
    with zipfile.ZipFile(q) as z:
        assert b"ENTITY" not in z.read("word/media/e.svg")


def test_sniff_overrides_extension(tmp_path):
    zp = tmp_path / "x.doc"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("word/_rels/document.xml.rels",
                   '<Relationships><Relationship Id="a" Type="x/image" Target="file:///etc/passwd" TargetMode="External"/></Relationships>')
    officeprep.precheck(zp, ".doc")
    officeprep.strip_external_links(zp, ".doc")  # zip content with an OLE extension is still stripped as OOXML
    with zipfile.ZipFile(zp) as z:
        assert b"file:" not in z.read("word/_rels/document.xml.rels")
    for ext in (".doc", ".xls", ".ppt", ".rtf"):
        for body in (b'<?xml version="1.0"?><x/>', b"\xef\xbb\xbf  <html></html>", b"<!DOCTYPE html>"):
            p = tmp_path / f"h{ext}"
            p.write_bytes(body)
            with pytest.raises(HTTPException) as e:
                officeprep.precheck(p, ext)
            assert "XML/HTML" in e.value.detail
    r = tmp_path / "r.doc"
    r.write_bytes(rb'{\rtf1 {\field{\*\fldinst INCLUDEPICTURE "file:///etc/passwd"}{\fldrslt }}}')
    officeprep.strip_external_links(r, ".doc")
    assert b"INCLUDEPICTURE" not in r.read_bytes()
    odt = tmp_path / "n.docx"
    odt.write_bytes(b"{\\rtf1 hi}")
    with pytest.raises(HTTPException):
        officeprep.precheck(odt, ".docx")


def test_limit_prefix_and_killed_mapping(monkeypatch):
    pre = convert.limit_prefix()
    assert pre and any(a.startswith("--as=") for a in pre) or pre[:2][1:2] == ["-c"]
    monkeypatch.setattr(shutil, "which", lambda n: None)
    pre = convert.limit_prefix()
    assert pre[1] == "-c"
    import subprocess as sp, sys as _sys
    r = sp.run(pre + [_sys.executable, "-c", "import resource;print(resource.getrlimit(resource.RLIMIT_AS)[0])"], capture_output=True, text=True)
    assert r.stdout.strip() == str(convert.SOFFICE_MAX_MEM_MB << 20)
    assert convert.killed_by_limit(-9) and convert.killed_by_limit(137) and not convert.killed_by_limit(1)


def test_soffice_killed_reports_too_big(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SOFFICE", "/fake/soffice")
    monkeypatch.setattr(convert, "_soffice", lambda s, w, f: subprocess.CompletedProcess([], -6, "", "bad_alloc"))
    p = tmp_path / "a.docx"
    p.write_bytes(b"x")
    with pytest.raises(HTTPException) as e:
        convert._office_to_pdf(p, tmp_path / "o.pdf")
    assert e.value.detail == "File quá lớn để chuyển đổi"


def _zip_with(tmp_path, name, entries, flavour="ooxml"):
    import zipfile as _z
    p = tmp_path / name
    with _z.ZipFile(p, "w") as z:
        if flavour == "odf":
            z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            z.writestr("content.xml", "<office:document-content/>")
        else:
            z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        for k, v in entries.items():
            z.writestr(k, v)
    return p


EVIL_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"><image href="file:///etc/x.png"/></svg>'


@pytest.mark.parametrize("name,entry,data,flavour", [
    ("a.docx", "word/media/x.png", "gz", "ooxml"),         # gzip SVG disguised as png
    ("b.docx", "word/x.dat", "plain", "ooxml"),             # SVG outside media dirs
    ("c.odt", "Object 1/x.png", "plain", "odf"),            # ODF object dir
])
def test_svg_detected_by_content(tmp_path, name, entry, data, flavour):
    import gzip
    import zipfile as _z
    from app import officeprep
    blob = gzip.compress(EVIL_SVG) if data == "gz" else EVIL_SVG
    p = _zip_with(tmp_path, name, {entry: blob}, flavour)
    officeprep.strip_external_links(p, p.suffix.lstrip("."))
    out = _z.ZipFile(p).read(entry)
    if data == "gz":
        out = gzip.decompress(out)
    assert b"file:///" not in out
