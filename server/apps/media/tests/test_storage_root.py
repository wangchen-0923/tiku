"""本地存储根 · 回归测试。

★★ 背景（2026-11-10 实测）：`LocalStorage` 曾经按 `os.getcwd()/.zf-storage`
   推断根目录。服务由 `start.py` 以 cwd=`server/` 启动，脚本习惯在仓库根执行，
   于是同一个 `oss_key` 落到两个目录：脚本写进去的图服务读不到，表现为
   「上传返回 201、读图 500 + `StorageError: 对象不存在`」。
   实测一天内积累 30 个这种文件、活跃资产里 1125 条在服务侧缺文件。

所以这里钉死三条不变量：
  1. 默认根必须是**绝对路径**，且等于 `BASE_DIR/.zf-storage`；
  2. 换个 cwd 再构造，必须得到**同一个根**（这条是回归的关键）；
  3. 显式 `root=` 与 `ZF_STORAGE_ROOT` 的优先级高于默认值。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from django.conf import settings

from apps.media.storage import LocalStorage


def test_default_root_is_absolute_base_dir():
    root = LocalStorage().root
    assert root.is_absolute(), f"默认存储根不是绝对路径：{root}"
    assert root == Path(settings.BASE_DIR) / ".zf-storage"


def test_default_root_does_not_follow_cwd(tmp_path, monkeypatch):
    """★ 回归点：以前的实现在这里会返回 tmp_path/.zf-storage。"""
    before = LocalStorage().root
    monkeypatch.chdir(tmp_path)
    after = LocalStorage().root
    assert after == before, (
        f"默认存储根随 cwd 漂移了：{before} → {after}。"
        "服务与脚本的 cwd 不同，会各写各的目录。")


def test_env_root_wins_over_default(tmp_path, monkeypatch):
    target = tmp_path / "env-store"
    monkeypatch.setenv("ZF_STORAGE_ROOT", str(target))
    assert LocalStorage().root == target


def test_explicit_root_wins_over_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZF_STORAGE_ROOT", str(tmp_path / "env-store"))
    explicit = tmp_path / "explicit-store"
    assert LocalStorage(root=explicit).root == explicit


def test_get_backend_uses_settings_root(tmp_path, monkeypatch):
    """`get_backend()` 必须把 `settings.ZF_OBJECT_STORAGE['root']` 传下去。

    这里显式清掉环境变量并改写 settings 字典，避免依赖运行 pytest 时的外部环境
    （否则「本机恰好设了 ZF_STORAGE_ROOT」会让这条测试假绿或假红）。
    """
    from apps.media import storage as storage_mod

    target = tmp_path / "cfg-store"
    monkeypatch.delenv("ZF_STORAGE_ROOT", raising=False)
    monkeypatch.setitem(settings.ZF_OBJECT_STORAGE, "root", str(target))
    monkeypatch.setattr(storage_mod, "_backend", None, raising=False)
    monkeypatch.setattr(storage_mod, "_override", None, raising=False)
    try:
        backend = storage_mod.get_backend()
        assert isinstance(backend, LocalStorage)
        assert backend.root == target
    finally:
        monkeypatch.setattr(storage_mod, "_backend", None, raising=False)
