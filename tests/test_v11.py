import contextlib
import io
import json
import os
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from rights_preflight import (
    LICENSES, check, credits_markdown, load_config, load_rules, read_xmp,
    resolve_license, scan,
)
from rights_preflight.__main__ import main

HERE = os.path.dirname(os.path.abspath(__file__))
XMP = (
    b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    b'<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
    b'xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/" '
    b'xmpRights:WebStatement="https://creativecommons.org/licenses/by-nd/4.0/">'
    b'<dc:rights><rdf:Alt><rdf:li xml:lang="x-default">CC BY-ND 4.0</rdf:li></rdf:Alt></dc:rights>'
    b'<dc:creator><rdf:Seq><rdf:li>Nora ND</rdf:li></rdf:Seq></dc:creator>'
    b'</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
)
XXE = b'<x:xmpmeta><!DOCTYPE x [<!ENTITY a "a">]></x:xmpmeta>'


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_with(chunk_kind, payload, idat=b"\x00\x00"):
    out = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    out += png_chunk(chunk_kind, payload)
    return out + png_chunk(b"IDAT", zlib.compress(idat)) + png_chunk(b"IEND", b"")


def itxt(text, compressed=False):
    flag = b"\x01" if compressed else b"\x00"
    body = zlib.compress(text) if compressed else text
    return b"XML:com.adobe.xmp\x00" + flag + b"\x00\x00\x00" + body


def ztxt(text):
    return b"XML:com.adobe.xmp\x00\x00" + zlib.compress(text)


class CompressedXmpTest(unittest.TestCase):
    def test_uncompressed_itxt_still_works(self):
        data = png_with(b"iTXt", itxt(XMP, compressed=False))
        x = read_xmp(data)
        self.assertEqual(x["creator"], "Nora ND")
        self.assertEqual(x["rights"], "CC BY-ND 4.0")

    def test_compressed_itxt_and_ztxt(self):
        for data in (png_with(b"iTXt", itxt(XMP, compressed=True)), png_with(b"zTXt", ztxt(XMP))):
            x = read_xmp(data)
            self.assertEqual(x["creator"], "Nora ND")
            self.assertEqual(x["web_statement"], "https://creativecommons.org/licenses/by-nd/4.0/")

    def test_scan_reads_compressed_png_xmp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        Path(tmp, "shot.png").write_bytes(png_with(b"zTXt", ztxt(XMP)))
        Path(tmp, "rights.json").write_text(json.dumps({
            "licenses": {"CC-BY-ND": {
                "name": "Creative Commons Attribution-NoDerivatives 4.0",
                "url": "https://creativecommons.org/licenses/by-nd/4.0/",
                "attribution": True, "commercial": True,
                "aliases": ["CC BY-ND 4.0", "https://creativecommons.org/licenses/by-nd/4.0/"],
            }},
            "rules": [{"glob": "*.png", "source": "https://example.com/shot"}],
        }))
        (f,) = scan(tmp)
        self.assertEqual(f["rights"]["license_id"], "CC-BY-ND")
        self.assertEqual(f["rights"]["author"], "Nora ND")
        self.assertEqual(check([f]), [])

    def test_malformed_zlib_and_xxe_fail_soft(self):
        bad = png_with(b"zTXt", b"XML:com.adobe.xmp\x00\x00not-zlib")
        self.assertEqual(read_xmp(bad), {})
        bomb_src = png_with(b"iTXt", itxt(XXE, compressed=True))
        self.assertEqual(read_xmp(bomb_src), {})

    def test_oversized_compressed_payload_rejected(self):
        huge = zlib.compress(b"A" * (4 * 1024 * 1024 + 64))
        data = png_with(b"zTXt", b"XML:com.adobe.xmp\x00\x00" + huge)
        self.assertEqual(read_xmp(data), {})


class CustomLicenseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        Path(self.tmp, "art.png").write_bytes(png_with(b"iTXt", itxt(XMP)))
        Path(self.tmp, "rights.json").write_text(json.dumps({
            "licenses": {
                "CC-BY-ND": {
                    "name": "Creative Commons Attribution-NoDerivatives 4.0",
                    "url": "https://creativecommons.org/licenses/by-nd/4.0/",
                    "attribution": True,
                    "commercial": False,
                    "aliases": ["CC BY-ND 4.0", "https://creativecommons.org/licenses/by-nd/4.0/"],
                }
            },
            "rules": [{"glob": "*.png", "source": "https://example.com/nd"}],
        }))

    def test_load_rules_stays_a_list_and_config_has_licenses(self):
        self.assertEqual(load_rules(self.tmp)[0]["glob"], "*.png")
        cfg = load_config(self.tmp)
        self.assertIn("CC-BY-ND", cfg["licenses"])
        self.assertEqual(cfg["licenses"]["CC-BY-ND"]["commercial"], False)

    def test_defaults_and_validation(self):
        Path(self.tmp, "rights.json").write_text(json.dumps({
            "licenses": {"Studio": {}},
            "rules": [],
        }))
        lic = load_config(self.tmp)["licenses"]["Studio"]
        self.assertEqual(lic, {"name": "Studio", "url": "", "attribution": True,
                               "commercial": True, "aliases": []})
        Path(self.tmp, "rights.json").write_text(json.dumps({"licenses": [], "rules": []}))
        with self.assertRaises(ValueError):
            load_config(self.tmp)
        Path(self.tmp, "rights.json").write_text(json.dumps({"licenses": {"": {}}, "rules": []}))
        with self.assertRaises(ValueError):
            load_config(self.tmp)
        Path(self.tmp, "rights.json").write_text(json.dumps({
            "licenses": {"X": {"attribution": "yes"}}, "rules": []}))
        with self.assertRaises(ValueError):
            load_config(self.tmp)

    def test_alias_matching_and_two_step_api(self):
        extra = load_config(self.tmp)["licenses"]
        self.assertEqual(resolve_license("CC BY-ND 4.0", extra), "CC-BY-ND")
        self.assertEqual(resolve_license("https://creativecommons.org/licenses/by-nd/4.0/", extra), "CC-BY-ND")
        self.assertIsNone(resolve_license("https://creativecommons.org/licenses/by-nd/4.0/"))
        files = scan(self.tmp)
        self.assertEqual(files[0]["rights"]["license_id"], "CC-BY-ND")
        self.assertEqual(files[0]["license_def"]["name"], "Creative Commons Attribution-NoDerivatives 4.0")
        self.assertEqual(check(files), [])
        problems = check(files, commercial=True)
        self.assertEqual([(p["path"], p["code"]) for p in problems], [("art.png", "non-commercial")])
        md = credits_markdown(files)
        self.assertIn("## Creative Commons Attribution-NoDerivatives 4.0 (CC-BY-ND)", md)
        self.assertIn("License: https://creativecommons.org/licenses/by-nd/4.0/", md)
        self.assertIn("- `art.png` by Nora ND, source: https://example.com/nd", md)

    def test_attribution_required_for_custom_license(self):
        Path(self.tmp, "rights.json").write_text(json.dumps({
            "licenses": {"CC-BY-ND": {"aliases": ["CC BY-ND 4.0"]}},
            "rules": [],
        }))
        files = scan(self.tmp)
        codes = sorted(p["code"] for p in check(files))
        self.assertEqual(codes, ["missing-source"])

    def test_isolation_does_not_mutate_builtin_table(self):
        before = list(LICENSES)
        scan(self.tmp)
        self.assertEqual(list(LICENSES), before)
        self.assertNotIn("CC-BY-ND", LICENSES)
        self.assertIsNone(resolve_license("CC-BY-ND"))
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other)
        Path(other, "x.png").write_bytes(png_with(b"iTXt", itxt(XMP)))
        (f,) = scan(other)
        self.assertIsNone(f["rights"]["license_id"])

    def test_cli_uses_custom_licenses(self):
        Path(self.tmp, "art.png.rights.json").write_text(json.dumps({
            "author": "Nora ND", "source": "https://example.com/nd"}))
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink):
            self.assertEqual(main(["check", self.tmp]), 0)
            self.assertEqual(main(["check", self.tmp, "--commercial"]), 1)
            self.assertEqual(main(["credits", self.tmp]), 0)
        self.assertIn("CC-BY-ND", Path(self.tmp, "CREDITS.md").read_text())


class StreamingScanTest(unittest.TestCase):
    def test_video_is_hashed_without_full_read(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        payload = b"\x00" * (200 * 1024)
        Path(tmp, "clip.mp4").write_bytes(payload)
        Path(tmp, "clip.mp4.rights.json").write_text(json.dumps({
            "license": "CC0", "author": "Cam", "source": "https://example.com/clip"}))
        real_open = open
        reads = []

        class Guard(io.BufferedReader):
            def read(self, n=-1):
                reads.append(n)
                if n is None or n < 0:
                    raise AssertionError("video file was fully read into memory")
                return super().read(n)

        def guarded_open(path, mode="r", *args, **kwargs):
            fh = real_open(path, mode, *args, **kwargs)
            if str(path).endswith(".mp4") and "b" in mode:
                return Guard(fh.detach())
            return fh

        with mock.patch("builtins.open", guarded_open):
            (f,) = scan(tmp)
        self.assertEqual(f["size"], len(payload))
        self.assertTrue(reads)
        self.assertTrue(all(n is not None and n > 0 for n in reads))
        self.assertEqual(f["rights"]["license_id"], "CC0")

    def test_png_scan_skips_idat_payload(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        Path(tmp, "big.png").write_bytes(png_with(b"iTXt", itxt(XMP, compressed=True), idat=b"\x00" * 4096))
        Path(tmp, "rights.json").write_text(json.dumps({
            "licenses": {"CC-BY-ND": {"aliases": ["CC BY-ND 4.0"]}},
            "rules": [{"glob": "*.png", "author": "Nora ND", "source": "https://example.com/nd"}],
        }))
        (f,) = scan(tmp)
        self.assertEqual(f["rights"]["license_id"], "CC-BY-ND")
        self.assertEqual(check([f]), [])

    def test_licenses_only_rights_json_and_custom_precedence(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        Path(tmp, "art.png").write_bytes(png_with(b"iTXt", itxt(XMP, compressed=True)))
        Path(tmp, "art.png.rights.json").write_text(json.dumps({
            "license": "Studio Non-Commercial",
            "author": "Studio",
            "source": "https://example.com/studio",
        }))
        Path(tmp, "rights.json").write_text(json.dumps({
            "licenses": {
                "Studio-NC": {
                    "name": "Studio Non-Commercial",
                    "commercial": False,
                    "attribution": True,
                }
            }
        }))
        (f,) = scan(tmp)
        self.assertEqual(f["rights"]["license_id"], "Studio-NC")
        self.assertEqual(check([f], commercial=False), [])
        self.assertEqual([p["code"] for p in check([f], commercial=True)], ["non-commercial"])


if __name__ == "__main__":
    unittest.main()
