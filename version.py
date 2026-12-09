#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目版本号的**唯一来源**：网页控制台、日志浮窗、CLI 都从这里取。

版本号使用 ``YYYY.MM.DD`` 格式，界面显示为 ``vYYYY.MM.DD``。

发版时只改 ``VERSION`` 一处，浮窗、网页、`hsctl --version` 会同时变。
"""

from __future__ import annotations

from pathlib import Path

#: 项目大名，浮窗品牌行、网页标题、HTTP Server 头都用它。
NAME = "Deepseek-Jev-Heartstone"

#: 版本号 = 发布日期，格式 ``YYYY.MM.DD``。**每次发版改成当天日期。**
VERSION = "2026.11.14"

ROOT = Path(__file__).resolve().parent


def version_label() -> str:
    """界面上的版本串，例如 ``v2026.10.17``。"""
    return f"v{VERSION}"


def version_info() -> dict:
    """给 HTTP 接口/CLI 用的结构化版本信息。"""
    return {
        "name": NAME,
        "version": VERSION,
        "label": version_label(),
    }
