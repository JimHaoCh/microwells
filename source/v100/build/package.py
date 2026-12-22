"""Build the 1.0.0 Windows application using our verified managed launcher.

Run python3 -B build/package.py [--check] from the project root. Standard
library only when rebuilding from the 1.0.0 release. A one-time bootstrap
from 0.8.5 uses CPython 3.12 and libdeflate.so.0 on Linux. Windows is not needed to assemble and inspect the resources.
Use --template for a verified original 0.8.5 executable, or the bundled
1.0.0 package if rebuilding the source distribution. The launcher code is not
recompiled by this script. Only resource data, MVID and
product metadata vary.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import uuid
import zipfile
import zlib

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "Microwell_Flow_v1.0.0.exe"
BASE = ROOT.parent / "base85/Microwell_Flow_v0.8.5.exe"
BASE_SHA = "0d1a2b63337fc30ba2e910baa98bc86732fd41ba3c546ad493ede4bb4352c663"
LAUNCHER_SHA = "bf7eaff1d769762eeb50f091b7e0da8aada7abbdde53d49cf1fc71f58e6bbe44"
RUNTIMES = {
    "arm64": "3ece6e22e6e46c295288c22656b10c932402bb0567ee0a6f5625a80306e37495",
    "x64": "6520a1465d665f1704355675300f49bb3821040746cd66bbcfea24834cd2c1d5",
    "x86": "5d3c8b78d6178f81862f47dc322caf46f4e10d1000eca8639513a45b5dc7b408",
}
# The 1.0.0 release retains the approved runtime metadata except for version.
INFO_SHA = {
    "arm64": "2be76b431c375be53e3e3f56ab688b5ba48ff8c417551386c46fddb35fc4b54d",
    "x64": "63815f55673084070c1e20923877706a5f96b81430e77af319168258b13bdaba",
    "x86": "9ec54a2b48e0ddc820b5f03c1bdc81d5581240ede03b2bb584bed1b2eb915a4e"
}
VENDOR_ICON_SHA = "29efb8b30dd40518714dffe37c1129e6bee13978df9fd5dca07f1c55430ac62a"
EXCLUDE = {"bench040", "simulator", "recovery040", "rc_reset", "rc_verify", "rehearse040", "scalecheck", "uitest"}
INFO = "payload/BUILD_INFO.json"
MACHINES = {"arm64": 0xaa64, "x64": 0x8664, "x86": 0x014c}
# All offsets are specific to the pinned, unsigned AnyCPU launcher above.
META, ASSEMBLY, WIN_VERSION = 45328832, 45330414, 45336840
# Resource layout is unchanged from 0.8.5.
SLOTS = {"common":3296, "arm64":719864, "x64":15560952, "x86":31336096}
ENDS = dict(zip(SLOTS, [*list(SLOTS.values())[1:],META]))
MANIFEST = 45330536
MVID = META + 0x173c


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def manifest(entries):
    return sha("".join(f"{sha(entries[k])}  {k}\n" for k in sorted(entries)).encode())


def u32(data, i):
    return struct.unpack_from("<I", data, i)[0]


def pe_header(data):
    pe = u32(data, 0x3c)
    require(data[:2] == b"MZ" and data[pe:pe+4] == b"PE\0\0", "Invalid Windows image")
    return pe


def verify_layout(data, slots=SLOTS):
    pe = pe_header(data)
    require(pe == 128 and len(data) == 45407744, "Wrong launcher size or PE layout")
    require(u32(data, pe+24+128) == 0, "A signed launcher requires a different build path")
    cli = u32(data, pe+24+208) - 0x1e00
    require(cli == 520 and u32(data,cli+16)==1 and u32(data,cli+24)-0x1e00==SLOTS["common"]
            and u32(data,cli+28) == META - SLOTS["common"]
            and u32(data,cli+8)-0x1e00==META and data[META:META+4]==b"BSJB", "Invalid CLR directory")
    # ManifestResource records point to the length prefix of each embedded ZIP.
    for i,(name,offset) in enumerate(slots.items()):
        rel, flags, name_index, external = struct.unpack_from("<IIHH",data,MANIFEST+12*i)
        key = META + 0x6ec + name_index
        require(offset%8 == 0 and flags == 1 and not external and rel+SLOTS["common"] == offset
                and data.startswith((name+".zip\0").encode(), key), "Resource directory mismatch: "+name)


def payload(data, name, slots=SLOTS):
    start = slots[name]
    limit = min((offset for offset in slots.values() if offset>start),default=META)
    end = start + 4 + u32(data,start)
    require(start+4 < end <= limit, "Bad resource length: "+name)
    return data[start+4:end]


def resource_members(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        items = {}
        seen = set()
        offset = 0
        # ZipFile reads using the directory. Also require the local headers
        # consumed by Windows to agree with that directory, entry for entry.
        for item in z.infolist():
            name = item.filename
            require(item.compress_type == zipfile.ZIP_DEFLATED and item.flag_bits == 0
                    and item.header_offset == offset and not item.extra and not item.comment,
                    "Unexpected ZIP record: " + name)
            header = item.FileHeader()
            require(blob.startswith(header, offset), "Inconsistent ZIP header: " + name)
            offset += len(header) + item.compress_size
            require(name.casefold() not in seen and not set(name.split("/")) & {"", ".", ".."}
                    and ":" not in name and "\\" not in name, "Invalid ZIP entry: "+name)
            seen.add(name.casefold())
            items[name] = z.read(item)  # also verifies CRC
        require(offset == z.start_dir and not z.comment, "Unexpected ZIP data")
        # The PE resource length must exclude all alignment padding.
        # ZIP readers can otherwise ignore a truncated or extended directory.
        end = len(blob)-22
        require(end>=0 and struct.unpack_from("<4s4H2IH", blob, end)==(
            b"PK\x05\x06",0,0,len(items),len(items),end-offset,offset,0),
            "Unexpected ZIP boundary or directory size")
        return items


def runtime(blob, arch, *, update):
    entries = resource_members(blob)
    info_bytes = entries.pop(INFO)
    info = json.loads(info_bytes)
    require(manifest(entries) == RUNTIMES[arch], "Unexpected runtime bytes: "+arch)
    exe = entries["payload/runtime/MicrowellFlow.exe"]
    machine = struct.unpack_from("<H",exe,pe_header(exe)+4)[0]
    require(machine == MACHINES[arch] and info["architecture"] == arch
            and info["hardware_validated"] is False and info["offline_preview"] is False
            and info["pyserial_sha256"] == "c4451db6ba391ca6ca299fb3ec7bae67a5c55dde170964c7a14ceefec02f2cf0",
            "Unexpected runtime configuration: "+arch)
    # Check Windows binaries and the paths resolved by the isolated interpreter.
    for name in ("python314.dll","_tkinter.pyd","tcl90.dll","tcl9tk90.dll","_ctypes.pyd"):
        image=entries["payload/runtime/"+name]
        require(struct.unpack_from("<H",image,pe_header(image)+4)[0]==MACHINES[arch],
                "Wrong architecture for "+arch+"/"+name)
    paths=entries["payload/runtime/python314._pth"].decode("ascii").splitlines()
    require([x for x in paths if x and not x.startswith("#")]==
            ["python314.zip",".","../app","../vendor"], "Unexpected Python search path")
    require("payload/runtime/tkinter/ttk.py" in entries and
            "payload/runtime/tkinter/font.py" in entries, "Missing Tk modules")
    if not update:
        require(info["version"] == "1.0.0" and sha(info_bytes) == INFO_SHA[arch],
                "Incorrect 1.0.0 runtime metadata: "+arch)
        return blob
    require(info["version"] == "0.8.5", "Expected 0.8.5 runtime metadata")
    info["version"] = "1.0.0"
    entries[INFO] = json.dumps(info,separators=(",",":")).encode()
    require(sha(entries[INFO]) == INFO_SHA[arch], "Unexpected build metadata")
    return common_zip(entries, bootstrap=True, compact_dll=arch=="arm64")


def common_files():
    items = {"Microwell.ico":(ROOT/"Microwell.ico").read_bytes()}
    for f in (ROOT/"payload/vendor").rglob("*"):
        if f.is_file() and "__pycache__" not in f.parts:
            items[f.relative_to(ROOT).as_posix()] = f.read_bytes()
    require(manifest(items)==VENDOR_ICON_SHA,"Vendor wheel or icon differs from verified release")
    base=ROOT/"payload/app"
    for folder in (base,base/"desktop"):
        for f in folder.glob("*.py"):
            if f.stem in EXCLUDE:
                continue
            require(not f.is_symlink() and re.fullmatch(r"[A-Za-z_]\w*\.py",f.name), "Unsafe module path")
            name=f.relative_to(ROOT).as_posix()
            items[name]=f.read_bytes()
            compile(items[name],name,"exec")
    require("payload/app/service_guard.py" in items, "Missing recovery interlock")
    require(items.get("payload/app/stats070.py", b"").strip(), "Missing statistics module")
    require(items.get("payload/app/tails077.py", b"").strip(), "Missing dispense diagnostics")
    require(items.get("payload/app/bundle077.py", b"").strip(), "Missing diagnostic bundler")
    require(items.get("payload/app/p8home079.py", b"").strip(), "Missing P8 home checks")
    require(items.get("payload/app/p1waste085.py", b"").strip(), "Missing P1 diversion checks")
    require(items.get("payload/app/comm083.py", b"").strip(), "Missing communication review")
    require(items.get("payload/app/outcome080.py", b"").strip(), "Missing schedule result labels")
    for m in ("startup081", "finish080", "ab078", "timeout078", "guidance077", "p8zero076", "bypass075", "center074", "severe074", "quick070", "progress070", "plan070", "station060", "pending060", "resume060", "welcome060", "naming060", "session060",
              "responsive061", "p0_review062", "monitor", "shell040", "widgets", "editor", "ratepreview068",
              "waste052", "recovery051", "__main__", "__init__", "rc_steps", "rc_match", "rc_recover", "rc_panel", "rc_route", "rate_policy", "application"):
        require(items.get("payload/app/desktop/"+m+".py", b"").strip(), "Missing or empty entry: "+m)
    require(b'VERSION = "1.0.0"' in items["payload/app/desktop/__init__.py"], "Incorrect application release")
    return items


class _CompactDeflate:
    """Single raw DEFLATE stream written by ZipFile during initial bootstrap."""
    def compress(self, data):
        import ctypes as c
        raw = bytes(data)
        lib = c.CDLL("libdeflate.so.0")
        allocate = lib.libdeflate_alloc_compressor
        allocate.argtypes, allocate.restype = (c.c_int,), c.c_void_p
        release = lib.libdeflate_free_compressor
        release.argtypes, release.restype = (c.c_void_p,), None
        compress = lib.libdeflate_deflate_compress
        compress.argtypes = (c.c_void_p, c.c_char_p, c.c_size_t, c.c_void_p, c.c_size_t)
        compress.restype = c.c_size_t
        target = c.create_string_buffer(len(raw)+65536)
        compressor = allocate(12)
        require(compressor, "Cannot allocate compressor")
        try:
            length = compress(compressor, raw, len(raw), target, len(target))
        finally:
            release(compressor)
        require(length > 0, "Unable to fit compressed bootstrap archive")
        packed = target.raw[:length]
        require(zlib.decompress(packed, -15)==raw, "Bootstrap compressor mismatch")
        return packed

    def flush(self):
        return b""


def common_zip(items, *, bootstrap=False, compact_dll=False):
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as z:
        for k in sorted(items):
            item = zipfile.ZipInfo(k, (2026,12,22,0,0,0))
            item.create_system=0
            item.external_attr=32
            # Only the initial build from the pinned 0.8.5 template needs
            # custom zlib memory levels. A rebuild from 1.0.0 uses the
            # verified runtime archives unchanged, including their ZIP bytes.
            mem = 8
            if bootstrap:
                if k in ("payload/runtime/python314.dll", "payload/runtime/unicodedata.pyd"):
                    mem = 6
                elif k.startswith("payload/runtime/libcrypto-3"):
                    mem = 7
            compact = compact_dll and k in {
                "payload/runtime/python314.dll", "payload/runtime/tcl90.dll",
                "payload/runtime/tcl9tk90.dll", "payload/runtime/sqlite3.dll"}
            if mem == 8 and not compact:
                z.writestr(item,items[k],compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
            else:
                # CPython 3.12's ZipFile API has no public memLevel option.
                # Supply a raw deflater before the first byte and keep all
                # headers, CRC, length and directory handling in zipfile.
                item.compress_type = zipfile.ZIP_DEFLATED
                with z.open(item, "w") as member:
                    require(hasattr(member, "_compressor"), "Use CPython 3.12 for bootstrapping")
                    if compact:
                        member._compressor = _CompactDeflate()
                    else:
                        member._compressor = zlib.compressobj(9, zlib.DEFLATED, -15, mem)
                    member.write(items[k])
    return out.getvalue()


def put(data, offset, expected, value):
    require(len(value)==len(expected) and data.startswith(expected,offset), f"Unexpected metadata at {offset}")
    data[offset:offset+len(value)] = value


def metadata(data):
    """Update fixed-width version fields of our pinned 0.8.5 launcher.
    check_cli_layout.py independently parses native and managed attributes.
    """
    require(sha(data)==BASE_SHA, "Incorrect predecessor")
    put(data, ASSEMBLY+4, struct.pack("<4H",0,8,5,0), struct.pack("<4H",1,0,0,0))
    put(data, WIN_VERSION, struct.pack("<7I",0xfeef04bd,65536,8,5<<16,8,5<<16,63),
        struct.pack("<7I",0xfeef04bd,65536,1<<16,0,1<<16,0,63))

    def replace(old,new,encoding,count):
        old,new = old.encode(encoding),new.encode(encoding)
        require(data.count(old,META)==count, "Unexpected predecessor metadata")
        offset = META
        for _ in range(count):
            offset = data.index(old,offset)
            put(data,offset,old,new)
            offset += len(new)

    replace(".V08.Launcher", ".V10.Launcher", "ascii", 1)
    for encoding,n in (("ascii",7),("utf-16le",9)):
        replace("0.8.5","1.0.0",encoding,n)
        require(data.count("1.0.0".encode(encoding),META)==n, "Unexpected launch metadata")
    replace("mw085-", "mw100-", "utf-16le", 2)


def launcher_sha(data):
    return sha(data[:SLOTS["common"]] + data[META:MVID]+data[MVID+16:])


def version_id(common):
    return uuid.UUID(bytes=hashlib.sha256(b"Microwell Flow 1.0.0\0"+common).digest()[:16],version=5).bytes_le


def verify(data, items):
    verify_layout(data)
    require(launcher_sha(data)==LAUNCHER_SHA,"Launcher code, version or metadata mismatch")
    require(data.count((ROOT/"build/launcher.manifest").read_bytes().replace(b"\r\n", b"\n"))==1,
            "Application manifest differs from source")
    for name,start in SLOTS.items():
        end = start + 4 + u32(data,start)
        require(end <= ENDS[name] and not any(data[end:ENDS[name]]),
                "Unexpected data following resource: "+name)
    common = payload(data,"common")
    require(resource_members(common)==items,"Packaged source differs from working tree")
    require(data[MVID:MVID+16]==version_id(common),"MVID does not match app")
    for arch in RUNTIMES:
        runtime(payload(data,arch),arch,update=False)
    print("Verified Windows package (static). CPython 3.14, Tk 9, pySerial 3.5.",len(items),"common entries, ARM64, x64, x86. SHA-256",sha(data))


def assemble(source,items):
    data=bytearray(source)
    old=sha(data)==BASE_SHA
    verify_layout(data)
    if old:
        metadata(data)
        verify_layout(data)
    require(launcher_sha(data)==LAUNCHER_SHA, "Expected verified Microwell launcher")
    if not old:
        require(data[MVID:MVID+16] == version_id(payload(data,"common")), "Damaged template MVID")
    blobs={"common":common_zip(items)}
    print("Common resource size",len(blobs["common"]), "bytes of",ENDS["common"]-SLOTS["common"]-4)
    for arch in RUNTIMES:
        blobs[arch]=runtime(payload(source,arch),arch,update=old)
    for k,blob in blobs.items():
        size=ENDS[k]-SLOTS[k]
        entry=struct.pack("<I",len(blob))+blob
        require(len(entry)<=size,"Resource growth requires recompiling the launcher: "+k)
        data[SLOTS[k]:ENDS[k]]=entry.ljust(size,b"\0")
    data[MVID:MVID+16]=version_id(blobs["common"])
    require(data[:SLOTS["common"]]==source[:SLOTS["common"]],"Launcher code changed")
    verify(data,items)
    return data


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true",help="Inspect the release without rebuilding")
    parser.add_argument("--template",type=Path,default=BASE if BASE.exists() else OUTPUT)
    parser.add_argument("--output",type=Path,default=OUTPUT)
    a=parser.parse_args()
    entries=common_files()
    if a.check:
        verify(a.output.read_bytes(),entries)
    else:
        source=a.template.read_bytes()
        if a.output.exists():
            require(a.output.resolve()!=BASE.resolve() and sha(a.output.read_bytes())!=BASE_SHA,
                    "Choose a new destination to preserve the 0.8.5 release")
        built=assemble(source,entries)
        temp=a.output.with_suffix(".exe.part")
        with temp.open("xb") as f:
            f.write(built)
        require(temp.read_bytes()==built,"File write failed")
        temp.replace(a.output)
        print(a.output)
