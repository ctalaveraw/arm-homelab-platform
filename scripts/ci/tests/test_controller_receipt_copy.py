import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "quietmesh/controller-receipt-copy.py"
spec = importlib.util.spec_from_file_location("receipt_copy", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ReceiptTests(unittest.TestCase):
    def test_copy_and_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dest = root / "dest"
            src.mkdir(mode=0o700)
            dest.mkdir(mode=0o700)
            name = "preflight-" + "a" * 64 + "-" + "b" * 16 + ".json"
            host = {
                "ok": True,
                "proposal_id": "a" * 64,
                "capture_authorized": False,
                "release_authorized": False,
            }
            doc = {
                **host,
                "reservation_state": "not_reserved",
                "pve": host,
                "pbs": host,
            }
            raw = json.dumps(doc).encode()
            (src / name).write_bytes(raw)
            (src / name).chmod(0o600)

            @contextmanager
            def directory(path, _uid):
                fd = os.open(
                    dest if str(path) == module.DEST else src,
                    os.O_RDONLY | os.O_DIRECTORY,
                )
                try:
                    yield fd
                finally:
                    os.close(fd)

            uid = os.geteuid()
            with (
                patch.object(module.os, "geteuid", return_value=uid or 1000),
                patch.object(
                    module.os,
                    "uname",
                    return_value=type("Host", (), {"nodename": module.base.HOST})(),
                ),
                patch.object(module.base, "directory", side_effect=directory),
                patch.object(module.base, "admit"),
                patch.object(
                    module.base,
                    "read",
                    side_effect=lambda fd, n, _uid: (
                        Path(os.readlink(f"/proc/self/fd/{fd}")) / n
                    ).read_bytes(),
                ),
            ):
                args = (
                    name,
                    "03482d24-f6c3-4049-9abe-fa17889990b9",
                    module.base.digest(raw),
                )
                self.assertEqual(module.copy(*args, review=True)["state"], "copy_ready")
                self.assertFalse((dest / name).exists())
                self.assertTrue(module.copy(*args)["source_retained"])
                self.assertTrue(module.copy(*args)["source_retained"])
                (dest / name).write_bytes(b"collision")
                with self.assertRaises(ValueError):
                    module.copy(*args)
                self.assertEqual((src / name).read_bytes(), raw)
