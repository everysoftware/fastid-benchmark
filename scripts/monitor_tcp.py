"""Read-only sampler for FastID container TCP acceptance and cgroup counters."""
import json
import subprocess
import time
from pathlib import Path

output = Path('results/studies/2026-12-04/tcp-diagnostic.jsonl')
while True:
    result = subprocess.run(
        ['docker', 'exec', 'fastid-benchmark-fastid-server-1', 'python', '-c',
         'from pathlib import Path; import collections,json; pids=[p for p in Path("/proc").iterdir() if p.name.isdigit() and (p/"comm").exists() and p.joinpath("comm").read_text().strip()=="gunicorn"]; ins={}; [(ins.setdefault(f.resolve().name[8:-1],set()).add(p.name)) for p in pids for f in (p/"fd").iterdir() if f.resolve().name.startswith("socket:[")]; st=collections.Counter(); own=collections.Counter(); rows=(Path("/proc/net/tcp").read_text()+Path("/proc/net/tcp6").read_text()).splitlines()[2:]; [(st.update([a[3]]), own.update(ins.get(a[9],{"UNACCEPTED"})) if a[3]=="01" else None) for a in map(str.split,rows) if len(a)>9 and a[1].endswith(":1F40")]; n=Path("/proc/net/netstat").read_text().splitlines(); keys={"ListenOverflows","ListenDrops","TCPReqQFullDoCookies","TCPReqQFullDrop"}; q={k:v for i in range(0,len(n),2) for k,v in zip(n[i].split()[1:],n[i+1].split()[1:]) if k in keys}; print(json.dumps({"states":dict(st),"established_owner":dict(own),"fds":{p.name:len(list((p/"fd").iterdir())) for p in pids},"listen":q,"cpu":Path("/sys/fs/cgroup/cpu.stat").read_text()}))'],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode:
        time.sleep(1)
        continue
    output.open('a').write(json.dumps({'timestamp': time.time(), **json.loads(result.stdout)}) + '\n')
    time.sleep(1)
