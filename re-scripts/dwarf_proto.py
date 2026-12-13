
import json,re,os
from elftools.elf.elffile import ELFFile
f=open('./native/lib/arm64-v8a/libbroad2c.so','rb'); e=ELFFile(f)
d=e.get_dwarf_info()
PK=['et.net','et.rr','et.aud','et.collect','et.lbs','et.serv','et.terminal','et.push','et.session','et.disp','et']
def full(c):
    c=c.lstrip('_'); parts=c.split('__')
    low=[p.lower() for p in parts]
    for pk in PK:
        pp=pk.split('.')
        if low[:len(pp)]==pp and len(parts)>len(pp): return pk, '.'.join(parts[len(pp):])
    return 'et','.'.join(parts[1:])
def resolve(die):
    ptr=0; arr=False
    while True:
        if die.tag=='DW_TAG_pointer_type': ptr+=1
        if die.tag=='DW_TAG_array_type': arr=True
        if die.tag in ('DW_TAG_structure_type','DW_TAG_enumeration_type','DW_TAG_base_type') : break
        if die.tag=='DW_TAG_typedef':
            n=die.attributes['DW_AT_name'].value.decode()
            if n in ('int32_t','uint32_t','int64_t','uint64_t','protobuf_c_boolean','ProtobufCBinaryData','size_t','float','double'): return n,ptr
            if n.startswith('Et__'): return n,ptr
        if 'DW_AT_type' not in die.attributes: return ('void',ptr)
        die=die.get_DIE_from_attribute('DW_AT_type')
    n=die.attributes.get('DW_AT_name'); n=n.value.decode() if n else '?'
    return n,ptr
SC={'int32_t':'int32','uint32_t':'uint32','int64_t':'int64','uint64_t':'uint64','protobuf_c_boolean':'bool','ProtobufCBinaryData':'bytes','float':'float','double':'double','char':'string','int':'int32','unsigned int':'uint32','long':'int64'}
msgs={}; enums={}
for cu in d.iter_CUs():
    top=cu.get_top_DIE(); name=top.attributes['DW_AT_name'].value.decode()
    if 'pb-c.c' not in name: continue
    for die in top.iter_children():
        nm=die.attributes.get('DW_AT_name'); nm=nm.value.decode() if nm else ''
        if die.tag=='DW_TAG_structure_type' and nm.startswith('_Et__') and nm not in msgs:
            mem=[]
            for m in die.iter_children():
                if m.tag!='DW_TAG_member': continue
                mn=m.attributes['DW_AT_name'].value.decode()
                if mn=='base': continue
                tn,ptr=resolve(m.get_DIE_from_attribute('DW_AT_type'))
                mem.append((mn,tn,ptr))
            msgs[nm]=(name.split('/')[-1],mem)
        if die.tag=='DW_TAG_enumeration_type' and nm.startswith('_Et__'):
            enums[nm]=[(c.attributes['DW_AT_name'].value.decode(), c.attributes['DW_AT_const_value'].value) for c in die.iter_children() if c.tag=='DW_TAG_enumerator']
out={}
def ptype(tn,ptr):
    if tn.startswith('Et__') or tn.startswith('_Et__'):
        pk,n=full(tn); return pk+'.'+n if True else n
    if tn=='char': return 'string'
    return SC.get(tn,'/*?'+tn+'*/bytes')
for nm,(src,mem) in msgs.items():
    pk,n=full(nm)
    names=[m[0] for m in mem]; lines=[]; num=0
    i=0
    while i<len(mem):
        mn,tn,ptr=mem[i]
        if mn.startswith('has_') or (mn.startswith('n_') and mn[2:] in names): i+=1; continue
        num+=1
        rep=('n_'+mn) in names
        base_ptr = ptr-(1 if rep else 0)
        t=ptype(tn,base_ptr)
        if tn.startswith('Et__') and '_Et__'+tn[4:] in enums or (tn.startswith('Et__') and ('_'+tn) in enums): pass
        lab='repeated' if rep else ('optional' if ('has_'+mn) in names or base_ptr>0 or t in('string',) else 'required')
        lines.append('  %s %s %s = %d;'%(lab,'.'+t if '.' in t else t,mn,num))
        i+=1
    out.setdefault(pk,[]).append('message %s { // C: %s (%s)\n%s\n}'%(n.replace('.','_'),nm,src,'\n'.join(lines)))
for nm,vals in enums.items():
    pk,n=full(nm)
    out.setdefault(pk,[]).append('enum %s {\n%s\n}'%(n.replace('.','_'),'\n'.join('  %s = %d;'%(a,b) for a,b in vals)))
os.makedirs('./proto',exist_ok=True)
for pk,items in out.items():
    open('./proto/%s.proto'%pk.replace('.','_'),'w').write('// Reconstructed from DWARF debug info in libbroad2c.so (protobuf-c structs).\n// Field ORDER is from the C struct layout; field NUMBERS are GUESSED (sequential) and UNVERIFIED.\nsyntax = "proto2";\npackage %s;\n\n'%pk + '\n\n'.join(items)+'\n')
print(len(msgs), len(enums), {k:len(v) for k,v in out.items()})
