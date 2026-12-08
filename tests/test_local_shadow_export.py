import json
import os
import socket
import tempfile
import unittest
from unittest.mock import patch
from local_shadow_export import Exporter


class ExportTests(unittest.TestCase):
    def test_disabled(self):
        with patch("local_shadow_export.socket.socket") as factory:
            e=Exporter()
            e.emit("tick",1.,1.1,142,1.)
            factory.assert_not_called()

    def test_missing_listener(self):
        with tempfile.TemporaryDirectory() as d:
            e=Exporter(os.path.join(d,"missing"))
            e.emit("tick",1.,1.1,142,1.)
            self.assertEqual(e.dropped,1)
            e.close()

    def test_events_rotation_and_drop(self):
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"feed")
            with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as receiver:
                receiver.bind(path)
                receiver.settimeout(1)
                e=Exporter(path)
                try:
                    e.emit("tick",1.,1.1,None,1.)
                    e.emit("tick",2.,1.1,142,2.)
                    e.emit("sample",3.,1.1,142,2.)
                    e.emit("tick",4.,1.1,245,4.)
                    rows=[json.loads(receiver.recv(2048)) for _ in range(3)]
                    self.assertEqual([r["sequence"] for r in rows],[2,3,4])
                    self.assertEqual([r["asset_id"] for r in rows],[142,142,245])
                    self.assertEqual(rows[0]["dropped"],1)
                    self.assertEqual(rows[1]["captured_at"],2.)
                    self.assertEqual(len({r["epoch"] for r in rows}),1)
                finally:
                    e.close()

    def test_nonblocking_failure(self):
        with patch("local_shadow_export.socket.socket") as factory:
            factory.return_value.sendto.side_effect=BlockingIOError
            e=Exporter("/tmp/test-shadow.sock")
            e.emit("tick",1.,1.1,142,1.)
            self.assertEqual(e.dropped,1)
            factory.return_value.setblocking.assert_called_once_with(False)
