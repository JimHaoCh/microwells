"""Check PE/CLR release fields, embedded archives and launcher integrity.
Use python -B build/check_cli_layout.py [candidate.exe] --baseline previous.exe
on a system with the original previous release. No native code is executed.
"""
from pathlib import Path
import argparse,hashlib,io,json,re,struct,uuid,zipfile

if not __debug__:
    raise SystemExit('Run without -O')
HERE=Path(__file__).resolve()
SOURCE=HERE.parents[1]
BASELINE=SOURCE.parent/'base85/Microwell_Flow_v0.8.5.exe'
BASE_SHA='0d1a2b63337fc30ba2e910baa98bc86732fd41ba3c546ad493ede4bb4352c663'

def sha(data):
    return hashlib.sha256(data).hexdigest()

def launch(path,current):
    data=path.read_bytes()
    major,minor,release=(1,0,0) if current else (0,8,5)
    ms=(major<<16)|minor
    version=f'{major}.{minor}.{release}'
    if not current:
        assert sha(data)==BASE_SHA, 'Expected the original 0.8.5 executable'
    n=lambda k:int.from_bytes(data[k:k+2],'little')
    u=lambda k:int.from_bytes(data[k:k+4],'little')
    pe=u(60)
    assert data[:2]==b'MZ' and data[pe:pe+4]==b'PE\0\0'
    opt=pe+24
    assert n(opt)==267 and u(opt+92)>14 and u(opt+96+8*4)==0
    sections=opt+n(pe+20)
    def rva(p):
        for k in range(n(pe+6)):
            q=sections+40*k
            if u(q+12)<=p<u(q+12)+u(q+16):
                return u(q+20)+p-u(q+12)
        raise ValueError('Unmapped section')
    ver_start=rva(u(opt+96+8*2))
    ver=data.index(struct.pack('<I',0xfeef04bd),ver_start)
    assert struct.unpack_from('<7I',data,ver)==(0xfeef04bd,65536,ms,release<<16,ms,release<<16,63)
    cli=rva(u(opt+96+8*14))
    md=rva(u(cli+8))
    assets=rva(u(cli+24))
    assert assets+u(cli+28)==md and data[md:md+4]==b'BSJB'
    p=md+16+u(md+12)
    cur=p+4
    streams={}
    for _ in range(n(p+2)):
        stop=data.index(b'\0',cur+8)
        name=data[cur+8:stop].decode()
        streams[name]=md+u(cur)
        cur=(stop+4)&~3
    tab=streams['#~']
    assert data[tab+6]==0
    valid=int.from_bytes(data[tab+8:tab+16],'little')
    widths={0:10,1:6,2:14,4:6,6:14,8:6,10:6,11:6,12:6,17:2,26:2,27:2,28:8,32:22,35:20,40:12,43:4}
    counts={}
    cur=tab+24
    for idx in range(64):
        if valid & (1<<idx):
            counts[idx]=u(cur)
            cur+=4
    table={}
    for idx,qty in counts.items():
        assert qty<1024
        table[idx]=cur
        cur+=widths[idx]*qty
    def label(i):
        s=streams['#Strings']+n(i)
        return data[s:data.index(b'\0',s)].decode()
    assert counts[32]==1 and counts[40]==4 and counts[0]==1
    name=label(table[32]+18)
    # Independently decode the managed assembly, the five release attributes,
    # the program cache name, and all nine Win32 version strings.
    prefix='Microwell_Flow_v'
    if current:
        assert '0.8.5'.encode() not in data[md:] and '0.8.5'.encode('utf-16le') not in data[md:]
    assert name==prefix+version and label(table[0]+2)==name+'.exe'
    product='Microwell Flow Desktop'
    title=product+' '+version+' Win'
    description=product+' for Windows, release '+version+' (Win)'
    info=version+'+win1'
    attr={'AssemblyTitleAttribute':title,
          'AssemblyProductAttribute':product,
          'AssemblyDescriptionAttribute':description,
          'AssemblyFileVersionAttribute':version+'.0',
          'AssemblyInformationalVersionAttribute':info}
    ranges=[]
    for i in range(counts[12]):
        p=table[12]+6*i
        if n(p)!=46:
            continue
        kind=n(p+2)
        assert kind%8==3 and 0<kind//8<=counts[10]
        member=table[10]+6*(kind//8-1)
        assert label(member+2)=='.ctor' and n(member)%8==1
        cls=label(table[1]+6*(n(member)//8-1)+2)
        if cls not in attr:
            continue
        v=attr.pop(cls).encode()
        if cls=='AssemblyFileVersionAttribute':
            assert n(p+4)==973
        blob=streams['#Blob']+n(p+4)
        assert data[blob:blob+len(v)+6]==bytes([len(v)+5,1,0,len(v)])+v+b'\0\0'
        ranges.append((blob,len(v)+6))
    assert not attr
    field=streams['#Blob']+n(table[11]+4)
    assert data[field+1:field+1+data[field]].decode('utf-16le')==title
    win={'Comments':description, 'FileDescription':title,
         'FileVersion':version+'.0', 'Assembly Version':version+'.0',
         'ProductName':product, 'ProductVersion':info,
         'InternalName':name+'.exe', 'OriginalFilename':name+'.exe',
         'LegalCopyright':' '}
    start=ver-40
    overhead=16
    assert n(start+2)==52 and u(start-28)==940-overhead
    ranges.append((start-28,4))
    for off,length in ((0,940),(160,780),(196,744)):
        assert n(start+off)==length-overhead
        ranges.append((start+off,2))
    assert not any(data[start+n(start):start+940])
    pos=start+220
    while pos<start+n(start):
        length=n(pos)
        assert length%4==0 and length>=12 and n(pos+4)==1
        key=data[pos+6:pos+length].decode('utf-16le').split('\0')[0]
        value=win.pop(key)
        offset=(pos+6+len(key)*2+2+3)&~3
        assert n(pos+2)==len(value)+1 and offset+2*(len(value)+1)<=pos+length
        assert data[offset:offset+2*(len(value)+1)].decode('utf-16le')==value+'\0'
        assert 0<=pos+length-offset-2*(len(value)+1)<4
        assert not any(data[offset+2*(len(value)+1):pos+length])
        pos+=length
    assert pos==start+n(start) and not win
    ranges.append((start+220,720))
    xml=(SOURCE/'build/launcher.manifest').read_text()
    if not current:
        xml=xml.replace('1.0.0.0',version+'.0').replace('.V10.Launcher','.V08.Launcher')
    assert data.count(xml.encode(),ver_start)==1
    ranges.append((data.index(xml.encode(),ver_start),len(xml.encode())))
    def mask(label,enc,count,width=None):
        buf=label.encode(enc)
        assert data.count(buf,md,ver_start)==count
        off=md
        for _ in range(count):
            i=data.index(buf,off,ver_start)
            length=len(buf) if width is None else width
            assert length>=len(buf) and not any(data[i+len(buf):i+length])
            ranges.append((i,length))
            off=i+length
    # Only mask validated data. Method bodies, metadata offsets, runtime
    # references and launcher interlocks are compared byte for byte.
    mask(name+'.exe\0','ascii',1,30)
    mask(name+'\0','ascii',1,26)
    mask(title,'utf-16le',2)
    mask('mw'+('100-' if current else '085-'),'utf-16le',2)

    assert struct.unpack_from('<4H',data,table[32]+4)==(major,minor,release,0)
    print(name,'version',version,'IL method count',counts[6])
    for i in range(counts[6]):
        method_rva=u(table[6]+14*i)
        if method_rva:
            assert rva(method_rva)<assets
    members={}
    prev=assets
    mid=streams['#GUID']+16*(n(table[0]+4)-1)
    for i in range(counts[40]):
        r=table[40]+12*i
        nm=label(r+8)
        assert n(r+10)==0 and u(r+4)==1 and nm not in members
        start=assets+u(r)
        if nm == 'arm64.zip':
            assert start == 719864, 'Wrong ARM64 resource offset'
        end=start+4+u(start)
        assert prev<=start<end<=md and start%8==0 and not any(data[prev:start])
        prev=end
        member=data[start+4:end]
        with zipfile.ZipFile(io.BytesIO(member)) as z:
            assert z.testzip() is None
            assert len(z.namelist())==len(set(k.casefold() for k in z.namelist()))
            assert all('\\' not in k and ':' not in k and all(t not in ('.','..','') for t in k.split('/')) for k in z.namelist())
            entries={f:sha(z.read(f)) for f in z.namelist()}
            if nm!='common.zip':
                meta='payload/BUILD_INFO.json'
                info=json.loads(z.read(meta))
                assert info.pop('version')==version and nm==info['architecture']+'.zip'
                entries[meta]=info
                for f in ('MicrowellFlow.exe','_tkinter.pyd','python314.dll','tcl90.dll','tcl9tk90.dll'):
                    pefile=z.read('payload/runtime/'+f)
                    head=struct.unpack_from('<I',pefile,60)[0]
                    assert pefile[head:head+4]==b'PE\0\0'
                    assert struct.unpack_from('<H',pefile,head+4)[0]=={'arm64':0xaa64,'x64':0x8664,'x86':0x14c}[info['architecture']]
            else:
                assert ('VERSION = "'+version+'"').encode() in z.read('payload/app/desktop/__init__.py')
                tag=hashlib.sha256(('Microwell Flow '+version+'\0').encode()+member).digest()[:16]
                assert data[mid:mid+16]==uuid.UUID(bytes=tag,version=5).bytes_le
            print(nm,start,end,len(entries),'members')
            members[nm]=entries
    assert not any(data[prev:md])
    assert sorted(members)==['arm64.zip','common.zip','x64.zip','x86.zip']
    if current:
        source=(SOURCE/'build/Launcher.cs').read_text()
        paths=re.findall(r'expected\.ContainsKey\(Path\.Combine\(folder, @"([^"]+)"\)\)', source)
        paths+=[re.search(r'const string Runtime = @"([^"]+)";',source)[1]]
        assert len(paths)==8 and len(set(paths))==8
        for file in paths:
            assert file.encode('utf-16le') in data[md:]
            for arch in ('arm64.zip','x64.zip','x86.zip'):
                assert file.replace('\\','/') in members[arch] or file.replace('\\','/') in members['common.zip']
        print('Validated 8 required files for all three runtime architectures')
        assert (SOURCE/'build/launcher.manifest').read_text().encode() in data[md:]
    # Compare the full image outside embedded archives. Allow only the MVID,
    # verified product/version fields to vary.
    checked=bytearray(data)
    checked[mid:mid+16]=bytes(16)
    checked[ver+8:ver+24]=bytes(16)
    checked[table[32]+4:table[32]+12]=bytes(8)
    for off,length in ranges:
        assert md<=off and off+length<=len(data)
        checked[off:off+length]=bytes(length)
    return members,data[:assets]+bytes(checked[md:])

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate',type=Path,nargs='?',default=SOURCE/'Microwell_Flow_v1.0.0.exe')
    parser.add_argument('--baseline',type=Path,default=BASELINE)
    args=parser.parse_args()
    old,original=launch(args.baseline,False)
    new,current=launch(args.candidate,True)
    assert original==current, 'Unapproved change outside embedded application resources'
    for arch in ('arm64.zip','x64.zip','x86.zip'):
        assert old[arch]==new[arch]
    def vendor(contents):
        return {k:v for k,v in contents['common.zip'].items() if not k.startswith('payload/app/')}
    assert vendor(old)==vendor(new)
    left,right=old['common.zip'],new['common.zip']
    assert set(left)<=set(right), 'A previously bundled module is missing'
    for module in ('tails077','bundle077','p8home079','outcome080','comm083','p1waste085'):
        key = 'payload/app/' + module + '.py'
        assert right.get(key)==sha((SOURCE/key).read_bytes()), 'Missing or stale module: ' + module
    required = ['startup081', 'finish080', 'center074', 'severe074', 'bypass075', 'p8zero076', 'guidance077', 'ab078', 'timeout078']
    for module in required:
        key = 'payload/app/desktop/' + module + '.py'
        assert key in right and right[key] == sha((SOURCE/key).read_bytes()), 'Missing or stale desktop module: ' + module
    print('Added or changed application files:',', '.join(sorted(k for k in right if left.get(k)!=right[k])))
    print('Independent PE/CLR checks passed. Launcher IL and vendor files unchanged. Runtime contents match except for release version.')
if __name__=='__main__':
    main()
