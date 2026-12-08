import getpass,secrets,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dashboard_auth import digest
p=getpass.getpass("New dashboard password (at least 16 characters): ")
if len(p)<16 or len(p)>256 or p!=getpass.getpass("Repeat password: "): raise SystemExit("Password rejected")
salt=secrets.token_bytes(16)
fd=os.open("/etc/eo-dashboard-password",os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,"w") as f: f.write(salt.hex()+":"+digest(p,salt).hex()+"\n")
print("Credential created")
