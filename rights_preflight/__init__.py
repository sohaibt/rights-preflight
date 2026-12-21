"""rights-preflight: rights gate for creative assets (fonts, images, audio, video, 3D)."""
import fnmatch
import hashlib
import json
import os
import re
import struct
import xml.etree.ElementTree as ET
import zlib

__version__ = "0.1.0"

# attribution: credits must name author and source. commercial: allowed in paid work.
LICENSES = {
    "CC0": {"name": "Creative Commons Zero 1.0", "url": "https://creativecommons.org/publicdomain/zero/1.0/", "attribution": False, "commercial": True},
    "CC-BY": {"name": "Creative Commons Attribution 4.0", "url": "https://creativecommons.org/licenses/by/4.0/", "attribution": True, "commercial": True},
    "CC-BY-SA": {"name": "Creative Commons Attribution-ShareAlike 4.0", "url": "https://creativecommons.org/licenses/by-sa/4.0/", "attribution": True, "commercial": True},
    "CC-BY-NC": {"name": "Creative Commons Attribution-NonCommercial 4.0", "url": "https://creativecommons.org/licenses/by-nc/4.0/", "attribution": True, "commercial": False},
    "OFL": {"name": "SIL Open Font License 1.1", "url": "https://openfontlicense.org/", "attribution": False, "commercial": True},
    "Apache-2.0": {"name": "Apache License 2.0", "url": "https://www.apache.org/licenses/LICENSE-2.0", "attribution": True, "commercial": True},
    "MIT": {"name": "MIT License", "url": "https://opensource.org/license/mit", "attribution": True, "commercial": True},
    "public-domain": {"name": "Public domain", "url": "https://creativecommons.org/publicdomain/mark/1.0/", "attribution": False, "commercial": True},
    "licensed-proprietary": {"name": "Licensed (proprietary)", "url": "", "attribution": False, "commercial": True},
    "ai-generated": {"name": "AI-generated", "url": "", "attribution": False, "commercial": True},
}


def _key(s):
    k = re.sub(r"[\s_]+", "-", s.strip()).upper()
    return re.sub(r"-V?\d+(\.\d+)*$", "", k)


_IDS = {_key(i): i for i in LICENSES}
_IDS.update({"PD": "public-domain", "PROPRIETARY": "licensed-proprietary", "AI": "ai-generated",
             "SIL-OFL": "OFL", "OFL-1.1": "OFL", "AI-GENERATED-CONTENT": "ai-generated"})

# Free-text / URL detection for embedded metadata. Order matters: NC and SA before plain BY.
_PATTERNS = [
    (r"publicdomain/zero|\bCC0\b|\bCC[ -]ZERO\b", "CC0"),
    (r"licenses/by-nc|\bCC[ -]BY[ -]NC\b|non-?commercial", "CC-BY-NC"),
    (r"licenses/by-sa/|\bCC[ -]BY[ -]SA\b", "CC-BY-SA"),
    (r"licenses/by/|\bCC[ -]BY\b(?![ -](SA|NC|ND))", "CC-BY"),
    (r"open font license|openfontlicense\.org|scripts\.sil\.org/ofl|\bOFL\b", "OFL"),
    (r"apache\.org/licenses|apache license", "Apache-2.0"),
    (r"\bMIT license\b|opensource\.org/licenses?/mit", "MIT"),
    (r"publicdomain/mark|\bpublic domain\b", "public-domain"),
]


def _custom_index(extra_licenses):
    ids, aliases = {}, {}
    if not extra_licenses:
        return ids, aliases
    for lid, spec in extra_licenses.items():
        ids[_key(lid)] = lid
        aliases[lid.strip().lower()] = lid
        aliases[spec.get("url", "").strip().lower()] = lid
        aliases[spec.get("name", "").strip().lower()] = lid
        for alias in spec.get("aliases") or []:
            aliases[alias.strip().lower()] = lid
            ids[_key(alias)] = lid
    aliases.pop("", None)
    return ids, aliases


def resolve_license(raw, extra_licenses=None):
    """Map a license ID, alias, name or URL to a LICENSES key, or None if unknown."""
    if not raw or not raw.strip():
        return None
    hit = _IDS.get(_key(raw))
    if hit:
        return hit
    ids, aliases = _custom_index(extra_licenses)
    hit = ids.get(_key(raw)) or aliases.get(raw.strip().lower())
    if hit:
        return hit
    for pat, lid in _PATTERNS:
        if re.search(pat, raw, re.I):
            return lid
    return None


MEDIA_TYPES = {
    "image": "png jpg jpeg gif webp svg tif tiff bmp psd heic avif exr ico",
    "audio": "wav mp3 ogg oga flac aac m4a aif aiff opus",
    "video": "mp4 mov webm mkv avi m4v",
    "font": "ttf otf ttc woff",
    "3d": "glb gltf obj fbx blend stl usdz dae 3ds ply",
}
EXT_TYPE = {"." + e: t for t, exts in MEDIA_TYPES.items() for e in exts.split()}
SKIP_DIRS = {"node_modules", "__pycache__"}
SIDECAR = ".rights.json"
FIELDS = ("license", "author", "source")


def read_font_names(data):
    """Return {nameID: text} from a TTF/OTF/TTC/WOFF 'name' table; {} if unreadable."""
    try:
        if data[:4] == b"wOFF":
            n = struct.unpack(">H", data[12:14])[0]
            for i in range(n):
                tag, off, clen, olen, _ = struct.unpack(">4sIIII", data[44 + 20 * i: 64 + 20 * i])
                if tag == b"name":
                    t = data[off:off + clen]
                    return _name_table(zlib.decompress(t) if clen < olen else t)
            return {}
        base = struct.unpack(">I", data[12:16])[0] if data[:4] == b"ttcf" else 0  # first font in a collection
        n = struct.unpack(">H", data[base + 4:base + 6])[0]
        for i in range(n):
            tag, _, off, length = struct.unpack(">4sIII", data[base + 12 + 16 * i: base + 28 + 16 * i])
            if tag == b"name":
                return _name_table(data[off:off + length])
    except (struct.error, zlib.error, IndexError):
        pass
    return {}


def _name_table(t):
    _, count, str_off = struct.unpack(">3H", t[:6])
    names = {}
    for i in range(count):
        plat, enc, lang, nid, length, off = struct.unpack(">6H", t[6 + 12 * i: 18 + 12 * i])
        raw = t[str_off + off: str_off + off + length]
        if plat in (0, 3):
            text = raw.decode("utf-16-be", "replace")
        elif plat == 1 and enc == 0:
            text = raw.decode("mac_roman", "replace")
        else:
            continue
        # Prefer English Windows records, else keep the first one seen.
        if nid not in names or (plat == 3 and lang == 0x409):
            names[nid] = text.strip()
    return names


_NS = {
    "{http://purl.org/dc/elements/1.1/}rights": "rights",
    "{http://purl.org/dc/elements/1.1/}creator": "creator",
    "{http://ns.adobe.com/xap/1.0/rights/}WebStatement": "web_statement",
    "{http://ns.adobe.com/xap/1.0/rights/}UsageTerms": "usage_terms",
    "{http://creativecommons.org/ns#}license": "cc_license",
    "{http://creativecommons.org/ns#}attributionURL": "cc_attribution_url",
}
_RDF_RES = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource"


_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_XMP_KEY = b"XML:com.adobe.xmp"
_XMP_MAX = 4 * 1024 * 1024
_HASH_CHUNK = 64 * 1024
_META_CAP = 8 * 1024 * 1024
_META_OVERLAP = 64 * 1024


def _inflate_xmp(payload):
    """zlib-decompress an XMP payload with a 4 MiB cap. None on bomb or corrupt data."""
    try:
        dec = zlib.decompressobj()
        out = dec.decompress(payload, _XMP_MAX + 1)
        if dec.unconsumed_tail or len(out) > _XMP_MAX:
            return None
        flushed = dec.flush()
        if len(out) + len(flushed) > _XMP_MAX:
            return None
        return out + flushed
    except zlib.error:
        return None


def _png_chunk_xmp(ctype, data):
    """Extract an XMP packet from iTXt/zTXt chunk bytes, or None."""
    if ctype == b"iTXt":
        nul = data.find(b"\x00")
        if nul < 0 or data[:nul] != _XMP_KEY or nul + 2 >= len(data):
            return None
        flag, method = data[nul + 1], data[nul + 2]
        rest = data[nul + 3:]
        lang = rest.find(b"\x00")
        if lang < 0:
            return None
        rest = rest[lang + 1:]
        trans = rest.find(b"\x00")
        if trans < 0:
            return None
        text = rest[trans + 1:]
        if flag == 0:
            return text
        if flag == 1 and method == 0:
            return _inflate_xmp(text)
        return None
    if ctype == b"zTXt":
        nul = data.find(b"\x00")
        if nul < 0 or data[:nul] != _XMP_KEY or nul + 1 >= len(data):
            return None
        if data[nul + 1] != 0:
            return None
        return _inflate_xmp(data[nul + 2:])
    return None


def _png_xmp_packet_from_bytes(data):
    if data[:8] != _PNG_SIG:
        return None
    i, n = 8, len(data)
    while i + 8 <= n:
        length, ctype = struct.unpack(">I4s", data[i:i + 8])
        i += 8
        if i + length + 4 > n:
            break
        chunk = data[i:i + length]
        i += length + 4
        packet = _png_chunk_xmp(ctype, chunk)
        if packet:
            return packet
        if ctype == b"IEND":
            break
    return None


def _parse_xmp_packet(packet):
    if not packet or b"<!DOCTYPE" in packet or b"<!ENTITY" in packet:
        return {}
    m = re.search(rb"<x:xmpmeta.*?</x:xmpmeta>", packet, re.S)
    if not m:
        return {}
    if b"<!DOCTYPE" in m.group(0) or b"<!ENTITY" in m.group(0):
        return {}
    try:
        tree = ET.fromstring(m.group(0))
    except ET.ParseError:
        return {}
    out = {}
    for el in tree.iter():
        for attr, val in el.attrib.items():  # short form: <rdf:Description xmpRights:WebStatement="...">
            if attr in _NS and val.strip():
                out.setdefault(_NS[attr], val.strip())
        if el.tag in _NS:
            texts = [t.strip() for t in el.itertext() if t.strip()]
            val = "; ".join(texts) if texts else el.get(_RDF_RES, "").strip()
            if val:
                out.setdefault(_NS[el.tag], val)
    return out


def read_xmp(data):
    """Return rights fields from the first XMP packet in the bytes; {} if none."""
    packet = _png_xmp_packet_from_bytes(data)
    if packet:
        parsed = _parse_xmp_packet(packet)
        if parsed:
            return parsed
    m = re.search(rb"<x:xmpmeta.*?</x:xmpmeta>", data, re.S)
    if not m:
        return {}
    return _parse_xmp_packet(m.group(0))


def _stream_png_xmp(fh):
    """Read PNG XMP by seeking past IDAT and non-XMP chunks. Never buffers pixel data."""
    if fh.read(8) != _PNG_SIG:
        return None
    while True:
        hdr = fh.read(8)
        if len(hdr) < 8:
            return None
        length, ctype = struct.unpack(">I4s", hdr)
        if ctype in (b"iTXt", b"zTXt"):
            if length > _META_CAP:
                fh.seek(length + 4, os.SEEK_CUR)
                continue
            chunk = fh.read(length)
            fh.seek(4, os.SEEK_CUR)
            packet = _png_chunk_xmp(ctype, chunk)
            if packet:
                return packet
        else:
            fh.seek(length + 4, os.SEEK_CUR)
        if ctype == b"IEND":
            return None


def _stream_image_xmp(path):
    with open(path, "rb") as fh:
        head = fh.read(8)
        fh.seek(0)
        if head == _PNG_SIG:
            packet = _stream_png_xmp(fh)
            return _parse_xmp_packet(packet) if packet else {}
        buf, total = b"", 0
        while total < _META_CAP:
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            buf = buf[-_META_OVERLAP:] + chunk if buf else chunk
            parsed = read_xmp(buf)
            if parsed:
                return parsed
        return read_xmp(buf) if buf else {}


def _hash_file(path):
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _first_license(*candidates, extra_licenses=None):
    """First candidate that resolves to a known license, else the first non-empty one (reported as unknown)."""
    cands = [c for c in candidates if c]
    for c in cands:
        if resolve_license(c, extra_licenses):
            return c
    return cands[0] if cands else None


def embedded_rights(kind, data, extra_licenses=None):
    if kind == "font":
        n = read_font_names(data)
        return {"license": _first_license(n.get(14), n.get(13), extra_licenses=extra_licenses),
                "author": n.get(9) or n.get(8) or n.get(0),
                "source": n.get(11) or n.get(12)}
    if kind == "image":
        x = read_xmp(data)
        return {"license": _first_license(x.get("cc_license"), x.get("web_statement"), x.get("rights"), x.get("usage_terms"),
                                          extra_licenses=extra_licenses),
                "author": x.get("creator"),
                "source": x.get("cc_attribution_url")}
    return {}


def _image_rights(path, extra_licenses=None):
    x = _stream_image_xmp(path)
    return {"license": _first_license(x.get("cc_license"), x.get("web_statement"), x.get("rights"), x.get("usage_terms"),
                                     extra_licenses=extra_licenses),
            "author": x.get("creator"),
            "source": x.get("cc_attribution_url")}


def _validate_licenses(raw, path):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(path + ": licenses must be an object of license ID definitions")
    out = {}
    for lid, spec in raw.items():
        if not isinstance(lid, str) or not lid.strip():
            raise ValueError(path + ": license IDs must be non-empty strings")
        if spec is None:
            spec = {}
        if not isinstance(spec, dict):
            raise ValueError(path + ": license " + lid + " must be an object")
        name = spec["name"] if "name" in spec else lid
        url = spec["url"] if "url" in spec else ""
        attribution = spec["attribution"] if "attribution" in spec else True
        commercial = spec["commercial"] if "commercial" in spec else True
        aliases = spec["aliases"] if "aliases" in spec else []
        if not isinstance(name, str) or not isinstance(url, str):
            raise ValueError(path + ": license " + lid + " name and url must be strings")
        if not isinstance(attribution, bool) or not isinstance(commercial, bool):
            raise ValueError(path + ": license " + lid + " attribution and commercial must be booleans")
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError(path + ": license " + lid + " aliases must be a list of strings")
        out[lid] = {"name": name, "url": url, "attribution": attribution,
                    "commercial": commercial, "aliases": list(aliases)}
    return out


def load_config(root):
    """Return {"rules": [...], "licenses": {...}} from rights.json. Missing file -> empty config."""
    path = os.path.join(root, "rights.json")
    if not os.path.exists(path):
        return {"rules": [], "licenses": {}}
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            if "rules" not in cfg and "licenses" not in cfg:
                raise KeyError("rules")
            rules = cfg.get("rules", [])
            if not isinstance(rules, list):
                raise TypeError
            licenses = _validate_licenses(cfg.get("licenses"), path)
        elif isinstance(cfg, list):
            rules, licenses = cfg, {}
        else:
            raise TypeError
        if not all(isinstance(r, dict) and isinstance(r.get("glob"), str) for r in rules):
            raise TypeError
        return {"rules": rules, "licenses": licenses}
    except ValueError as e:
        if str(e).startswith(path):
            raise
        raise ValueError(path + ": expected an object with a rules list of glob/license/author/source entries")
    except (KeyError, TypeError):
        raise ValueError(path + ": expected an object with a rules list of glob/license/author/source entries")


def load_rules(root):
    return load_config(root)["rules"]


def _rule_for(rel, rules):
    for r in rules:
        g = r["glob"]
        if fnmatch.fnmatchcase(rel, g) or ("/" not in g and fnmatch.fnmatchcase(os.path.basename(rel), g)):
            return r
    return {}


def _read_sidecar(path):
    with open(path, encoding="utf-8") as f:
        side = json.load(f)
    if not isinstance(side, dict):
        raise ValueError("not a JSON object")
    return side


def scan(root):
    """List media files under root with type, size, sha256 and resolved rights."""
    cfg = load_config(root)
    rules, extra = cfg["rules"], cfg["licenses"]
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(filenames):
            kind = EXT_TYPE.get(os.path.splitext(name)[1].lower())
            if not kind:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            size, digest = _hash_file(full)
            entry = {"path": rel, "type": kind, "size": size, "sha256": digest}
            if kind == "font":
                with open(full, "rb") as fh:
                    emb = embedded_rights("font", fh.read(), extra)
            elif kind == "image":
                emb = _image_rights(full, extra)
            else:
                emb = {}
            side, errors = {}, []
            if os.path.exists(full + SIDECAR):
                try:
                    side = _read_sidecar(full + SIDECAR)
                except (ValueError, UnicodeDecodeError) as e:
                    errors.append("cannot read " + name + SIDECAR + ": " + str(e))
            rule = _rule_for(rel, rules)
            rights, origin = {}, {}
            for field in FIELDS:
                rights[field] = None
                for label, src in (("sidecar", side), ("rules", rule), ("embedded", emb)):
                    val = src.get(field)
                    if isinstance(val, str) and val.strip():
                        rights[field], origin[field] = val.strip(), label
                        break
            rights["license_id"] = resolve_license(rights["license"], extra)
            entry["rights"], entry["rights_from"] = rights, origin
            lid = rights["license_id"]
            if lid and lid in extra:
                entry["license_def"] = extra[lid]
            if errors:
                entry["errors"] = errors
            out.append(entry)
    return out


def write_manifest(files, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"tool": "rights-preflight", "version": __version__, "files": files}, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _license_info(lid, entry=None, extra_licenses=None):
    if lid in LICENSES:
        return LICENSES[lid]
    if extra_licenses and lid in extra_licenses:
        return extra_licenses[lid]
    if entry and entry.get("license_def") and entry["rights"].get("license_id") == lid:
        return entry["license_def"]
    return None


def check(files, commercial=False, extra_licenses=None):
    """Return a list of problems: dicts with path, code and message. Empty list means ship it."""
    problems = []

    def add(f, code, msg):
        problems.append({"path": f["path"], "code": code, "message": msg})

    for f in files:
        for err in f.get("errors", []):
            add(f, "bad-sidecar", err)
        r = f["rights"]
        lid = r["license_id"]
        if not r["license"]:
            add(f, "missing-license", "no license in sidecar, rights.json or embedded metadata")
            continue
        lic = _license_info(lid, f, extra_licenses) if lid else None
        if not lid or not lic:
            add(f, "unknown-license", "unknown license: " + r["license"])
            continue
        if lic["attribution"]:
            for field in ("author", "source"):
                if not r[field]:
                    add(f, "missing-" + field, lid + " requires attribution: add " + field)
        if commercial and not lic["commercial"]:
            add(f, "non-commercial", lid + " does not allow commercial use")
    return problems


def credits_markdown(files, extra_licenses=None):
    """CREDITS.md text: one section per license (table order), unresolved files last."""
    groups = {}
    custom = dict(extra_licenses or {})
    for f in files:
        lid = f["rights"]["license_id"]
        groups.setdefault(lid, []).append(f)
        if lid and lid not in LICENSES and f.get("license_def"):
            custom.setdefault(lid, f["license_def"])
    out = ["# Credits", "", "Generated by rights-preflight. Grouped by license.", ""]
    order = list(LICENSES) + [lid for lid in custom if lid not in LICENSES] + [None]
    for lid in order:
        if lid not in groups:
            continue
        if lid:
            lic = _license_info(lid, groups[lid][0], custom)
            if not lic:
                continue
            out += ["## %s (%s)" % (lic["name"], lid), ""]
            if lic["url"]:
                out += ["License: " + lic["url"], ""]
        else:
            out += ["## Unknown or missing license", ""]
        for f in groups[lid]:
            r = f["rights"]
            line = "- `%s`" % f["path"]
            if r["author"]:
                line += " by " + r["author"]
            if r["source"]:
                line += ", source: " + r["source"]
            if not lid and r["license"]:
                line += " (license: %s)" % r["license"]
            out.append(line)
        out.append("")
    # Custom IDs that check() could not resolve still land in the unknown group via lid None only.
    leftover = [lid for lid in groups if lid not in order and lid is not None]
    for lid in leftover:
        out += ["## Unknown or missing license", ""] if "## Unknown or missing license" not in out else []
        for f in groups[lid]:
            r = f["rights"]
            line = "- `%s`" % f["path"]
            if r["license"]:
                line += " (license: %s)" % r["license"]
            out.append(line)
        out.append("")
    return "\n".join(out)
