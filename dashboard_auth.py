import hashlib,hmac,secrets,time
from pathlib import Path
from collections import deque

def digest(password,salt):
    return hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1,dklen=32)

class Auth:
    def __init__(self,path):
        salt,expected=Path(path).read_text().strip().split(":")
        self.salt=bytes.fromhex(salt)
        self.expected=bytes.fromhex(expected)
        if len(self.salt)!=16 or len(self.expected)!=32: raise ValueError("Invalid credential")
        self.sessions={}
        self.attempts=deque()
    def login(self,password):
        now=time.monotonic()
        while self.attempts and now-self.attempts[0]>=60: self.attempts.popleft()
        if len(self.attempts)>=5: return None
        self.attempts.append(now)
        if not isinstance(password,str) or len(password)>256: return None
        if not hmac.compare_digest(digest(password,self.salt),self.expected): return None
        self.sessions={k:v for k,v in self.sessions.items() if v>now}
        if len(self.sessions)>=32: self.sessions.pop(next(iter(self.sessions)))
        token=secrets.token_urlsafe(32)
        self.sessions[token]=now+28800
        return token
    def valid(self,token):
        return isinstance(token,str) and self.sessions.get(token,0)>time.monotonic()
    def revoke(self,token):
        self.sessions.pop(token,None)
