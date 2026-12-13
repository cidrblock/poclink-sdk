
import re,glob
PK=['et.net','et.rr','et.aud','et.collect','et.lbs','et.serv','et.terminal','et.push','et.session','et.disp','et']
def f(m):
    ref=m.group(1)
    for pk in PK:
        if ref.startswith(pk+'.'):
            rest=ref[len(pk)+1:]
            if '.' not in rest or pk=='et' and rest.split('.')[0] in [p.split('.')[1] for p in PK if '.' in p]: return '.'+ref
            return '.'+pk+'.'+rest.replace('.','_')
    return '.'+ref
for fn in glob.glob('proto/*.proto'):
    s=open(fn).read()
    s=re.sub(r' \.((?:et)(?:\.[A-Za-z_]+)+) ', lambda m:' '+f(m)+' ', s)
    # imports
    pk=re.search(r'package ([\w.]+);',s).group(1)
    deps=sorted(set(re.findall(r' \.(et(?:\.[a-z]+)?)\.[A-Z]',s))-{pk})
    imp=''.join('import "%s.proto";\n'%d.replace('.','_') for d in deps)
    s=s.replace('package %s;\n'%pk,'package %s;\n%s'%(pk,imp),1)
    open(fn,'w').write(s)
