import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import workspace as app


class ServerData(unittest.TestCase):
    def test_first_upload_survives_reindex(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copy(app.ROOT / "工作区.json", root)
            (root / "工作台").mkdir()
            app.build_catalog(root)
            content = "集合与函数".encode()
            result = app.store_upload(root, "集合.md", "必修第一册", 1, "备课稿",
                                      io.BytesIO(content), len(content))
            self.assertEqual((root / result["path"]).read_bytes(), content)
            app.build_catalog(root)
            catalog = json.loads((root / "工作台/catalog.json").read_text("utf-8"))
            self.assertIn(result["path"], [row["path"] for row in catalog["items"]])
