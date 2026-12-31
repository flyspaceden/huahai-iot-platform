// 插 USB 改联网方式时在盒子上跑的脚本。只回结果码，密码不读回浏览器。

/** 依次是：没读到卡、没信号、拨号没成、联上了但连不上平台。 */
export type LteResult = 'OK' | 'NO_SIM' | 'NO_SIGNAL' | 'FAILED' | 'TIMEOUT'
export const lteFailure: Record<Exclude<LteResult, 'OK'>, string> = {
  NO_SIM: '4G 没试通：没读到 SIM 卡，请看卡有没有插好',
  NO_SIGNAL: '4G 没试通：没有信号，请看天线有没有接好',
  FAILED: '4G 没试通：拨号没成功，请看 SIM 卡有没有欠费或停机',
  TIMEOUT: '4G 联上了，但连不上平台，请稍后再试',
}

// 顺序和数值照 firmware/ed1_v2/net_link.py 的 LteLink，不能随意改。
// 先关 WiFi，否则连平台时走的可能是 WiFi。
// 4G 模块开着时再按开机脚反而会关机：盒子存的设置用到 4G 时，先不按、开一次看能不能读到卡；按过还没读到就再按一次。
export const TRY_LTE = `import network, time, machine
def _lte(apn, host):
 begin=time.ticks_ms()
 n=None
 def passed(since,limit): return time.ticks_diff(time.ticks_ms(),since)>=limit
 def quiet(f,*a):
  try: return f(*a)
  except Exception: return None
 def online(): return quiet(n.isconnected) is True or quiet(n.status)==6
 def card():
  c=quiet(n.iccid)
  return bool(c) and len(str(c))>8
 def signal():
  v=quiet(n.csq)
  return type(v) is int and 0<v<99
 def wait(ready,limit):
  since=time.ticks_ms()
  while not ready():
   if passed(since,limit): return False
   time.sleep_ms(1000)
  return True
 def start():
  quiet(n.active,True)
  time.sleep_ms(1000)
  if apn: quiet(n.apn,apn)
  return wait(card,10000)
 def stop():
  quiet(n.active,False)
  time.sleep_ms(3000)
 w=network.WLAN(network.STA_IF)
 quiet(w.disconnect)
 quiet(w.active,False)
 try:
  found=False
  for press in (False,True,True) if _uses_lte() else (True,True):
   if n is not None: stop()
   machine.Pin(3,machine.Pin.OUT,value=1)
   if press:
    key=machine.Pin(48,machine.Pin.OUT,value=0)
    key.value(1)
    time.sleep_ms(1000)
    key.value(0)
    time.sleep_ms(2000)
   if n is None: n=network.LTE()
   found=start()
   if found: break
  if not found: return 'NO_SIM'
  for turn in range(3):
   if turn:
    if passed(begin,150000): return 'FAILED'
    stop()
    if not start(): return 'NO_SIM'
   if not wait(signal,40000): return 'NO_SIGNAL'
   quiet(n.connect_unb)
   if wait(online,20000): break
  else: return 'FAILED'
  import socket
  for turn in range(3):
   s=None
   try:
    info=socket.getaddrinfo(host,443)[0]
    s=socket.socket(info[0],info[1],info[2])
    s.settimeout(10)
    s.connect(info[-1])
    return 'OK'
   except Exception: time.sleep_ms(1000)
   finally:
    if s: quiet(s.close)
  return 'TIMEOUT'
 finally:
  if n is not None: quiet(n.active,False)
`

// 读写 /network_settings.json。格式和校验照 firmware/ed1_v2/net_switch.py：有一处不合格，盒子会整份不认，退回装机 WiFi。
export const NETWORK_FILE = `import os, json, binascii, hashlib
_NP='/network_settings.json'
_NT=_NP+'.tmp'
def _sha(b): return binascii.hexlify(hashlib.sha256(b).digest()).decode()
def _config():
 ns={'__name__':'device_config'}
 with open('/device_config.py') as f: exec(f.read(),ns)
 return ns
def _wifi():
 ns=_config()
 return [v if type(v) is str else '' for v in (ns.get('WIFI_SSID'),ns.get('WIFI_PASSWORD'))]
def _mark(): return _sha('\\0'.join(_wifi()).encode())
def _keys(v,*n): return type(v) is dict and set(v)==set(n)
def _good(v):
 if not _keys(v,'version','primary','backup','lte','wifi'): return False
 p,b,l,w=v['primary'],v['backup'],v['lte'],v['wifi']
 if type(v['version']) is not int or v['version']<0 or p not in ('WIFI','LTE') or type(b) is not bool: return False
 if l is not None and not (_keys(l,'apn') and type(l['apn']) is str and len(l['apn'])<101 and all('!'<=c<='~' for c in l['apn'])): return False
 if w is not None and not (_keys(w,'ssid','password') and type(w['ssid']) is str and 0<len(w['ssid'].encode())<33 and type(w['password']) is str and w['password']): return False
 return v['version']==0 or ((w is not None or not (b or p=='WIFI')) and (l is not None or not (b or p=='LTE')))
def _load(path):
 try:
  with open(path,'rb') as f: s=json.loads(f.read().decode())
 except Exception: return None
 if not _keys(s,'schema','current','previous','trying','rejected','config_mark','switch_count','last_switch','app_ok'): return None
 if s['schema']!='HH-NETWORK-STATE-v1' or type(s['switch_count']) is not int: return None
 for n in ('current','previous'):
  if s[n] is not None and not _good(s[n]): return None
 if s['last_switch'] is not None and type(s['last_switch']) is not dict: return None
 for n in ('config_mark','app_ok'):
  if s[n] is not None and type(s[n]) is not str: return None
 return s
def _old():
 try: os.stat(_NP)
 except OSError:
  s=_load(_NT)
  if s is not None: os.rename(_NT,_NP)
  return s
 return _load(_NP)
def _uses_lte():
 s=_old()
 return bool(s) and any(type(v) is dict and (v.get('primary')=='LTE' or v.get('backup')) for v in (s['current'],s['previous'],s['trying']))
def _saved(ssid):
 s=_old()
 found=[_wifi()]
 if s and s['current'] and s['current']['wifi']:
  w=s['current']['wifi']
  found.insert(0 if s['config_mark'] in (None,_mark()) else 1,[w['ssid'],w['password']])
 for name,password in found:
  if name==ssid and password: return password
 return None
def _network(text,want):
 if _sha(text.encode())!=want: raise ValueError()
 new=json.loads(text)
 w=new['wifi']
 if w and not w['password']:
  w['password']=_saved(w['ssid'])
  if not w['password']: return 'NO_PASSWORD'
 if not _good(new) or new['version']<1: raise ValueError()
 old=_old() or {}
 last=old.get('current')
 if last and all(last[n]==new[n] for n in ('primary','backup','lte','wifi')): last=old.get('previous')
 state={'schema':'HH-NETWORK-STATE-v1','current':new,'previous':last,'trying':None,'rejected':None,'config_mark':_mark(),'switch_count':old.get('switch_count',0),'last_switch':old.get('last_switch'),'app_ok':old.get('app_ok')}
 raw=json.dumps(state).encode()
 try:
  with open(_NT,'wb') as f: f.write(raw)
  with open(_NT,'rb') as f: back=f.read()
  if _sha(back)!=_sha(raw) or _load(_NT)!=state: raise ValueError()
 except Exception:
  try: os.remove(_NT)
  except OSError: pass
  raise
 if hasattr(os,'sync'): os.sync()
 os.rename(_NT,_NP)
 if hasattr(os,'sync'): os.sync()
 return 'DONE'
`
