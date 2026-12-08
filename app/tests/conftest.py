"""在任何测试模块导入应用配置前，隔离默认数据目录。"""
import os
import sys
import tempfile

import pytest

os.environ["DATA_ROOT"] = tempfile.mkdtemp(prefix="pixiv-tracker-pytest-")


@pytest.fixture(autouse=True)
def _reset_auth_cancel_events():
    yield
    auth_mod = sys.modules.get("src.auth")
    if auth_mod is not None:
        auth_mod._cancel_event.clear()
        auth_mod._code_event.clear()
