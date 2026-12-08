import unittest,tempfile
from pathlib import Path
from dashboard_auth import Auth,digest
class AuthTests(unittest.TestCase):
    def test_login_revoke_limit(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"password";salt=b"x"*16
            p.write_text(salt.hex()+":"+digest("test-password",salt).hex())
            a=Auth(p)
            self.assertFalse(a.valid(None))
            self.assertIsNone(a.login("wrong"))
            token=a.login("test-password")
            self.assertTrue(a.valid(token))
            a.revoke(token)
            self.assertFalse(a.valid(token))
            for _ in range(3): a.login("wrong")
            self.assertIsNone(a.login("test-password"))
