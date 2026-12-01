"""Issue #100: Azure への要求を、DEBUG のログに記録すること（何をしているかがログで分かるように）。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from finfet_abs.azure.backend import AccountRef, AuthRef, BackendError, ContainerRef
from finfet_abs.azure.storage import AzureBackend

T = datetime(2026, 11, 20, tzinfo=timezone.utc)


def props(name: str):
    return SimpleNamespace(name=name, size=10, blob_type="BlockBlob", blob_tier="Archive", archive_status="rehydrate-pending-to-hot",
                           rehydrate_priority="Standard", etag='"0x1"', content_settings=None, creation_time=T,
                           last_modified=T, blob_tier_change_time=T, metadata={})


class _Pages:
    def __init__(self, pages):
        self._it = iter(pages)
        self.continuation_token = None

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)


class _Container:
    def __init__(self, fail: bool = False):
        self.fail = fail

    def list_blobs(self, **kw):
        return SimpleNamespace(by_page=lambda continuation_token=None: _Pages([[props("a/1.log"), props("a/2.log")]]))

    def get_blob_client(self, name):
        def get_props():
            if self.fail:
                raise BackendError("BlobNotFound", "Blob が見つかりません。", status=404)
            return props(name)
        return SimpleNamespace(get_blob_properties=get_props)


class _Factory:
    def __init__(self, cc):
        self.cc = cc

    def service(self, account, container=None):
        return SimpleNamespace(get_container_client=lambda c: self.cc)


TARGET = ContainerRef(AccountRef("stexample01", auth=AuthRef("account_key")), "logs")


class AzureLogTest(unittest.TestCase):
    def test_requests_logged_at_debug(self) -> None:
        be = AzureBackend(_Factory(_Container()))
        with self.assertLogs("finfet_abs.azure.storage", "DEBUG") as cm:
            page = be.list_blobs_page(TARGET, "a/")
            be.get_properties(TARGET, "a/1.log")
        self.assertEqual(len(page.items), 2)
        text = "\n".join(cm.output)
        self.assertIn("Azure: 一覧の取得 stexample01/logs prefix='a/'（2 件", text)
        self.assertIn("Azure: プロパティの取得 stexample01/logs/a/1.log", text)
        self.assertTrue(all(":DEBUG:" in line or line.startswith("DEBUG:") for line in cm.output), cm.output)

    def test_failure_logged(self) -> None:
        be = AzureBackend(_Factory(_Container(fail=True)))
        with self.assertLogs("finfet_abs.azure.storage", "DEBUG") as cm, self.assertRaises(BackendError):
            be.get_properties(TARGET, "a/9.log")
        self.assertIn("に失敗しました", "\n".join(cm.output))


if __name__ == "__main__":
    unittest.main()
