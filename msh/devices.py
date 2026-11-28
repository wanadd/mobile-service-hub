"""Read-only detection; serials remain local, never included in telemetry."""
import subprocess,re,shutil

def run(args): return subprocess.run(args,check=True,capture_output=True,text=True,timeout=15).stdout.strip()
def scan_android():
    if not shutil.which('adb'): return {'available':False,'devices':[]}
    devices=[]
    for line in run(['adb','devices','-l']).splitlines()[1:]:
        bits=line.split()
        if len(bits)<2 or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',bits[0]): continue
        serial,state=bits[:2]; d={'local_id':serial,'state':state,'platform':'android'}
        if state=='device':
            for k,prop in [('model','ro.product.model'),('os','ro.build.version.release'),('manufacturer','ro.product.manufacturer')]:
                try: d[k]=run(['adb','-s',serial,'shell','getprop',prop])[:100]
                except (subprocess.SubprocessError,OSError): d[k]=''
        devices.append(d)
    return {'available':True,'devices':devices}
def scan_ios():
    if not shutil.which('idevice_id') or not shutil.which('ideviceinfo'): return {'available':False,'devices':[]}
    devices=[]
    for serial in run(['idevice_id','-l']).splitlines():
        if not re.fullmatch(r'[A-Za-z0-9-]{8,80}',serial): continue
        d={'local_id':serial,'platform':'ios','state':'detected'}
        try:
            for k,prop in [('model','ProductType'),('os','ProductVersion')]: d[k]=run(['ideviceinfo','-u',serial,'-k',prop])[:100]
            d['state']='readable'
        except (subprocess.SubprocessError,OSError): d['state']='not_readable'
        devices.append(d)
    return {'available':True,'devices':devices}
