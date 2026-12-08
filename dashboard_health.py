"""Read-only Linux host metrics and whitelisted systemd service states."""
import shutil
import subprocess
import time
from pathlib import Path

UNITS=("eo-broker","eo-broker-shadow","eo-v3-report.timer","eo-v3-web")
def cpu_counters():
    values=[int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    return sum(values),values[3]+values[4]

def snapshot():
    mem={}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key,value=line.split(":",1)
        if key in ("MemTotal","MemAvailable"):
            mem[key]=int(value.split()[0])*1024
    disk=shutil.disk_usage("/")
    states={}
    for unit in UNITS:
        try:
            p=subprocess.run(["/usr/bin/systemctl","is-active",unit],capture_output=True,text=True,timeout=1)
            state=p.stdout.strip()
            states[unit]=state if state in ("active","inactive","failed","activating","deactivating","reloading") else "unknown"
        except (OSError,subprocess.TimeoutExpired):
            states[unit]="unknown"
    total,idle=cpu_counters()
    return dict(timestamp=time.time(),cpu_total=total,cpu_idle=idle,
                memory_total=mem["MemTotal"],memory_available=mem["MemAvailable"],
                disk_total=disk.total,disk_used=disk.used,
                uptime_seconds=float(Path("/proc/uptime").read_text().split()[0]),
                services=states)
