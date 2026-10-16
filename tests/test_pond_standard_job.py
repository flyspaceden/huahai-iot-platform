import base64
import json
import runpy
from pathlib import Path
from types import SimpleNamespace


def test_standard_job_sends_large_payload_over_stdin_and_continues_batches(monkeypatch):
    from huahai_iot.pond_standards import PROOF_KEYS
    module=runpy.run_path(str(Path(__file__).parents[1]/'deploy/remote-sensing/database_registry.py'))
    expected={k:'fixture' for k in PROOF_KEYS}|{'metric_code':41206,'unit':'mg/L'}
    raw=expected|{'observed_at_ms':1792152000000,'value':2,'quality':'SUSPECT','calibration_state':'UNVERIFIED','source_type':'DEVICE'}
    row={'profile':{'water_type':'FRESH','updated_at':'2026-10-01T00:00:00Z'},'readings':[{'original':raw,'expected':expected}]*32}
    payload={'checked_at':'2026-10-16T12:00:00+00:00','ponds':[row]*100}
    outputs=[json.dumps(payload).encode(),b'100',b'{"checked_at":"2026-10-16T12:00:00+00:00","ponds":[]}'];calls=[]
    def run(args,**kwargs):
        calls.append((args,kwargs));return SimpleNamespace(stdout=outputs.pop(0))
    monkeypatch.setattr(module['subprocess'],'run',run)
    module['evaluate_standards']()
    args,kwargs=calls[1];assert len(kwargs['input'])>128*1024 and max(map(len,args))<300
    line=kwargs['input'].splitlines()[0].decode();assert line.startswith("\\set pond_batch '") and line.endswith("'")
    decoded=json.loads(base64.b64decode(line[len("\\set pond_batch '"):-1]))
    assert decoded['ponds'][0]['readings'][0]['status']=='INSUFFICIENT'
    assert len(calls)==3
