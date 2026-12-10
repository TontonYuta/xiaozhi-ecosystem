"""Unit tests for Smart Home Scenes, Device Sleep Timers & Android TV Upgrade (`smart_scenes.py`)."""

from __future__ import annotations

import smart_scenes
import termux_bridge


def test_run_smart_scenes_movie_sleep_work():
    tv_calls: list[dict] = []
    ir_calls: list[dict] = []
    ph_calls: list[dict] = []
    pc_calls: list[dict] = []

    res_m = smart_scenes.run_scene(
        "xem phim",
        tv_fn=lambda a: (tv_calls.append(a) or {"ok": True, "message": "TV OK"}),
        ir_fn=lambda a: (ir_calls.append(a) or {"ok": True, "message": "AC OK"}),
        phone_fn=lambda a: (ph_calls.append(a) or "Silent OK"),
        pc_fn=lambda a: (pc_calls.append(a) or (200, {"ok": True, "message": "PC OK"})),
    )
    assert res_m["ok"] is True and res_m["scene"] == "movie"
    assert tv_calls[-1]["query"] == "smarttube"
    assert ir_calls[-1]["temp"] == 25 and ph_calls[-1]["target"] == "silent"

    res_s = smart_scenes.run_scene(
        "đi ngủ",
        tv_fn=lambda a: (tv_calls.append(a) or {"ok": True, "message": "TV Off"}),
        ir_fn=lambda a: (ir_calls.append(a) or {"ok": True, "message": "AC 27"}),
        phone_fn=lambda a: (ph_calls.append(a) or "Silent"),
        pc_fn=lambda a: (pc_calls.append(a) or (200, {"ok": True, "message": "Locked"})),
    )
    assert res_s["ok"] is True and res_s["scene"] == "sleep"
    assert pc_calls[-1]["target"] == "lock"


def test_device_sleep_timer_set_list_cancel():
    smart_scenes.cancel_device_timer("all")
    r1 = smart_scenes.set_device_timer("tv", 30)
    assert r1["ok"] is True and "30 phút" in r1["message"]
    timers = smart_scenes.list_device_timers()
    assert len(timers) == 1 and timers[0]["device"] == "tv"

    rc = smart_scenes.cancel_device_timer(r1["timer_id"])
    assert rc["ok"] is True
    assert smart_scenes.list_device_timers() == []


def test_android_tv_upgrade_boost_and_smarttube(tmp_path, monkeypatch):
    monkeypatch.setattr(smart_scenes, "APK_CACHE_DIR", str(tmp_path / "apk_cache"))
    adb_cmds: list[list[str]] = []

    def fake_adb(ip: str, args: list[str]):
        adb_cmds.append(args)
        return True, "Success"

    r_boost = smart_scenes.upgrade_android_tv("boost_tv", tv_ip="192.168.1.90", adb_runner=fake_adb)
    assert r_boost["ok"] is True and any("trim-caches" in " ".join(c) for c in adb_cmds)

    # Pre-seed fake cached APK so no real download happens in unit test
    cache_dir = tmp_path / "apk_cache"
    cache_dir.mkdir()
    fake_apk = cache_dir / "smarttube_v24.0.apk"
    fake_apk.write_bytes(b"0" * 150_000)

    r_inst = smart_scenes.upgrade_android_tv(
        "install_smarttube",
        tv_ip="192.168.1.90",
        adb_runner=fake_adb,
        release_fetcher=lambda: ("https://example.com/smarttube.apk", "v24.0"),
    )
    assert r_inst["ok"] is True and r_inst["version"] == "v24.0"
    assert adb_cmds[-1][0] == "install"


def test_smart_home_scene_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "smart_home_scene" in names
