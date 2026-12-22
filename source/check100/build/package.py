"""Build the 1.0.0 Windows offline viewer using our verified managed launcher.

Run python3 -B build/package.py [--check] from the project root. Standard
library only. Windows is not needed to assemble and inspect the resources.
Use --template for a verified original 0.8.5 executable, or the bundled
1.0.0 Check package if rebuilding the source distribution. The launcher code is not
recompiled by this script. Its path checks require the viewer assets and Tk modules.
The viewer ships without the device drivers and the controller.
For a rebuild from the bundled EXE use --template Microwell_Check_v1.0.0.exe
--output rebuilt.exe. Use --check --output rebuilt.exe to verify the result.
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
OUTPUT = ROOT / "Microwell_Check_v1.0.0.exe"
BASE = ROOT.parent / "base85/Microwell_Check_v0.8.5.exe"
BASE_SHA = "ae72b2811186beef64b48a1d599e0f4bf85bcccf1893820f51ec168913bedafa"
LAUNCHER_SHA = "7e07b723e5c334d9c3b54303d6821d1d1ba228da3f31cb9d99d9da1c48230aaf"
RUNTIMES = {
    "arm64": "3ece6e22e6e46c295288c22656b10c932402bb0567ee0a6f5625a80306e37495",
    "x64": "6520a1465d665f1704355675300f49bb3821040746cd66bbcfea24834cd2c1d5",
    "x86": "5d3c8b78d6178f81862f47dc322caf46f4e10d1000eca8639513a45b5dc7b408",
}
# Only BUILD_INFO differs from the base CPython and Tk runtime archives.
INFO_SHA = {
    "arm64": "485be3be519706c88613ce7da88eca6993eb35ffb0e0d4cd52bb72b5048ffc37",
    "x64": "7d4c9d44a1b5397a51abacea1797298a1158ae28b64eed3ea279692841932f4f",
    "x86": "d821ffa21fdfc6213fd134ccd78377a82dca2a4ebc292a346e5fe541e2137a0b"
}
ICON_SHA = "ea15b1aa5447467eba48c99c6639ed0cd02baf205f3618fdc82fedf16800afdd"
INFO = "payload/BUILD_INFO.json"
MACHINES = {"arm64": 0xaa64, "x64": 0x8664, "x86": 0x014c}
# All offsets are specific to the pinned, unsigned AnyCPU launcher above.
META, ASSEMBLY, WIN_VERSION = 45328832, 45330414, 45336840
# Resource bounds, manifest offsets and method bodies stay fixed.
SLOTS = {"common":3296, "arm64":588792, "x64":15560952, "x86":31336096}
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
            and info["hardware_validated"] is False,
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
    require(all(x in entries for x in ("payload/runtime/tkinter/dialog.py", "payload/runtime/tkinter/constants.py")),
            "Missing viewer Tk modules")
    if not update:
        require(info.get("offline_preview") is True and "pyserial_sha256" not in info
                and info.get("app") == "Microwell Check Viewer", "Wrong viewer metadata")
        require(info["version"] == "1.0.0" and sha(info_bytes) == INFO_SHA[arch],
                "Incorrect 1.0.0 runtime metadata: "+arch)
        return blob
    require(info["version"] == "0.8.5", "Expected 0.8.5 runtime metadata")
    info.update(version="1.0.0", app="Microwell Check Viewer", offline_preview=True)
    entries[INFO] = json.dumps(info,separators=(",",":")).encode()
    require(sha(entries[INFO]) == INFO_SHA[arch], "Unexpected build metadata")
    return common_zip(entries, bootstrap=True)


def common_files():
    items = {"Microwell.ico":(ROOT/"Microwell.ico").read_bytes()}
    require(sha(items["Microwell.ico"]) == ICON_SHA, "Unrecognized icon")
    names = {"desktop/__init__.py","desktop/__main__.py","desktop/ratepreview068.py","evidence068.py","compare610.py","trend070.py"}
    base = ROOT/"payload/app"
    require({f.relative_to(base).as_posix() for f in base.rglob("*.py")} == names,
            "Expected only approved offline viewer modules")
    for name in sorted(names):
        src = base/name
        require(not src.is_symlink() and src.is_file(), "Unexpected source path")
        data = src.read_bytes()
        require(data.strip(), "Empty viewer source: "+name)
        compile(data, name, "exec")
        items["payload/app/"+name] = data
    require(b'VERSION = "1.0.0"' in items["payload/app/desktop/__init__.py"], "Incorrect application release")
    items["payload/check/diagnostics_readonly-notice_100.txt"] = (
        b"Microwell Check Viewer 1.0.0. Offline analysis of existing run records.\n"
        b"No COM device access or hardware commands. Reports are local files.\n")
    items["payload/check/diagnostic_package_member_list.json"] = json.dumps(
        {k: sha(items[k]) for k in sorted(items)}, sort_keys=True, indent=2).encode()
    return items


def common_zip(items, *, bootstrap=False):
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
            if mem == 8:
                z.writestr(item,items[k],compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
            else:
                # CPython 3.12's ZipFile API has no public memLevel option.
                # Supply a raw deflater before the first byte and keep all
                # headers, CRC, length and directory handling in zipfile.
                item.compress_type = zipfile.ZIP_DEFLATED
                with z.open(item, "w") as member:
                    require(hasattr(member, "_compressor"), "Use CPython 3.12 for bootstrapping")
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
    replace("mc085-", "mc100-", "utf-16le", 2)
    replace("diagnostics_readonly-notice_085.txt", "diagnostics_readonly-notice_100.txt", "utf-16le", 1)


def launcher_sha(data):
    return sha(data[:SLOTS["common"]] + data[META:MVID]+data[MVID+16:])


def version_id(common):
    return uuid.UUID(bytes=hashlib.sha256(b"Microwell Check 1.0.0\0"+common).digest()[:16],version=5).bytes_le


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
    print("Verified Windows package (static). CPython 3.14, Tk 9, offline viewer.",len(items),"common entries, ARM64, x64, x86. SHA-256",sha(data))


def assemble(source,items):
    data=bytearray(source)
    old=sha(data)==BASE_SHA
    original_slots = SLOTS
    verify_layout(data, original_slots)
    if old:
        metadata(data)
        verify_layout(data)
    require(launcher_sha(data)==LAUNCHER_SHA, "Expected verified Microwell launcher")
    if not old:
        require(data[MVID:MVID+16] == version_id(payload(data,"common")), "Damaged template MVID")
    blobs={"common":common_zip(items)}
    print("Common resource size",len(blobs["common"]), "bytes of",ENDS["common"]-SLOTS["common"]-4)
    for arch in RUNTIMES:
        blobs[arch]=runtime(payload(source,arch,original_slots),arch,update=old)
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
