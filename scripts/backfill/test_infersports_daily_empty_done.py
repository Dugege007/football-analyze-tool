#!/usr/bin/env python3
"""空采不得写入 InferSports state.done。"""
import os

os.environ.setdefault("FAT_DISABLE_DOTENV", "1")
os.environ.setdefault("INFERSPORTS_API_KEY", "test-key-not-used")

from infersports_daily import should_mark_done


def test_should_mark_done_rejects_empty_and_skipped():
    assert should_mark_done({"day": "2026-12-01", "finished": 351}) is True
    assert should_mark_done({"day": "2026-12-01", "finished": 0, "batches": 0}) is False
    assert should_mark_done({"day": "2026-12-01", "skipped": "reserve"}) is False
    assert should_mark_done({"day": "2026-12-01", "finished": 0, "skipped": "reserve"}) is False
    assert should_mark_done({}) is False
    assert should_mark_done(None) is False
