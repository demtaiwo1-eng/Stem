import ast
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class TusCreationHeaderTests(unittest.TestCase):
    def test_supabase_creation_and_patch_use_tus_media_types(self):
        source = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "upload_tus")
        isolated = ast.Module(body=[function], type_ignores=[])
        namespace = {"os": os, "Path": Path}
        exec(compile(isolated, "app.py", "exec"), namespace)

        calls = {}

        class Response:
            def __init__(self, headers=None):
                self.headers = headers or {}
                self.ok = True

            def raise_for_status(self):
                return None

        def post(url, headers, timeout):
            calls["post"] = {"url": url, "headers": headers, "timeout": timeout}
            return Response({"Location": "/storage/v1/upload/resumable/session-1", "Upload-Offset": "0"})

        def patch_request(url, headers, data, timeout):
            calls["patch"] = {"url": url, "headers": headers, "data": data, "timeout": timeout}
            return Response({"Upload-Offset": str(len(data))})

        fake_requests = SimpleNamespace(post=post, patch=patch_request)
        namespace["requests"] = fake_requests

        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "result.zip"
            file_path.write_bytes(b"test-result-bytes")
            upload = {
                "bucket": "stem-results",
                "path": "jobs/test/result.zip",
                "contentType": "application/zip",
                "accessToken": "test-access-token",
            }
            with patch.dict(os.environ, {
                "STEM_STORAGE_URL": "https://project.storage.supabase.co",
                "STEM_SUPABASE_URL": "https://project.supabase.co",
                "STEM_SUPABASE_ANON_KEY": "test-publishable-key",
            }):
                namespace["upload_tus"](upload, file_path)

        self.assertEqual(calls["post"]["headers"]["Content-Type"], "application/offset+octet-stream")
        self.assertEqual(calls["post"]["headers"]["Upload-Length"], str(file_path.stat().st_size) if file_path.exists() else "17")
        self.assertEqual(calls["patch"]["headers"]["Content-Type"], "application/offset+octet-stream")
        self.assertEqual(calls["patch"]["headers"]["Upload-Offset"], "0")
        self.assertEqual(calls["patch"]["data"], b"test-result-bytes")


if __name__ == "__main__":
    unittest.main()
