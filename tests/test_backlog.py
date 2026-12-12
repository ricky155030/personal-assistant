import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
from fastapi.testclient import TestClient
import pytest

import backlog_store as store
import main


def test_backlog_store_crud_and_dispatch(tmp_path: Path):
    db_file = tmp_path / "backlog.db"

    item1 = store.add_backlog_item(
        title="重構行情快取鎖機制",
        project="market-ticker",
        context="高併發輪詢時需避免阻塞主執行緒",
        source_query="行情更新偶發延遲",
        db_path=db_file,
    )
    item2 = store.add_backlog_item(
        title="補齊排程器異常告警",
        project="personal-assistant",
        db_path=db_file,
    )

    assert item1["status"] == "pending"
    assert item1["project"] == "market-ticker"
    assert store.count_pending_backlog(db_path=db_file) == 2

    pending_items = store.list_backlog_items(status="pending", db_path=db_file)
    assert len(pending_items) == 2
    assert {it["id"] for it in pending_items} == {item1["id"], item2["id"]}

    dispatched = store.mark_backlog_dispatched(item1["id"], task_id="herdr-01", db_path=db_file)
    assert dispatched is not None
    assert dispatched["status"] == "ready"
    assert dispatched["dispatch_task_id"] == "herdr-01"
    assert store.count_pending_backlog(db_path=db_file) == 2
    prompt = store.build_dispatch_prompt(dispatched)
    assert "@market-ticker" in prompt
    assert dispatched["id"] in prompt
    assert "重構行情快取鎖機制" in prompt
    assert "worker_cli.py" in prompt
    assert "--role backlog" in prompt
    assert "--worktree" in prompt
    assert "嚴禁在主對話直接修改業務程式碼" in prompt
    assert "高併發輪詢時需避免阻塞主執行緒" not in prompt
    assert "行情更新偶發延遲" not in prompt

    worker_prompt = store.build_dispatch_prompt(dispatched, include_context=True)
    assert worker_prompt == store.build_worker_prompt(dispatched)
    assert dispatched["id"] in worker_prompt
    assert "@market-ticker" in worker_prompt
    assert "重構行情快取鎖機制" in worker_prompt
    assert "高併發輪詢時需避免阻塞主執行緒" in worker_prompt
    assert "行情更新偶發延遲" in worker_prompt
    archived = store.archive_backlog_item(item2["id"], db_path=db_file)
    assert archived is not None
    assert archived["status"] == "archived"
    assert store.count_pending_backlog(db_path=db_file) == 1

    assert len(store.list_backlog_items(status="all", db_path=db_file)) == 2
    assert store.delete_backlog_item(item1["id"], db_path=db_file) is True
    assert store.get_backlog_item(item1["id"], db_path=db_file) is None
    assert store.delete_backlog_item("nonexistent", db_path=db_file) is False

    with pytest.raises(ValueError):
        store.add_backlog_item(title="   ", db_path=db_file)


def test_backlog_rest_api_endpoints_and_quota(tmp_path: Path):
    db_file = tmp_path / "api_backlog.db"
    client = TestClient(main.app)

    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ):
        unauth = client.get("/api/backlog")
        assert unauth.status_code == 401

        headers = {"X-Agent-Key": "test-secret-key"}

        res_create = client.post(
            "/api/backlog",
            json={
                "title": "支援 WebSocket 斷線自動重連",
                "project": "personal-assistant",
                "context": "指數退避重連並保留未送出佇列",
                "source_query": "行動網路切換後連線中斷",
            },
            headers=headers,
        )
        assert res_create.status_code == 200
        body_create = res_create.json()
        assert body_create["status"] == "ok"
        assert body_create["pending_count"] == 1
        item_id = body_create["item"]["id"]

        res_quota = client.get("/api/quota", headers=headers)
        assert res_quota.status_code == 200
        assert res_quota.json()["pending_backlog_count"] == 1

        res_list = client.get("/api/backlog?status=pending", headers=headers)
        assert res_list.status_code == 200
        assert len(res_list.json()["items"]) == 1

        res_patch = client.patch(
            f"/api/backlog/{item_id}",
            json={"title": "支援 WS 指數退避自動重連", "status": "pending"},
            headers=headers,
        )
        assert res_patch.status_code == 200
        assert res_patch.json()["item"]["title"] == "支援 WS 指數退避自動重連"

        res_dispatch = client.post(f"/api/backlog/{item_id}/dispatch", headers=headers)
        assert res_dispatch.status_code == 200
        disp_data = res_dispatch.json()
        assert disp_data["item"]["status"] == "ready"
        assert disp_data["pending_count"] == 1
        assert "@personal-assistant" in disp_data["dispatch_prompt"]

        # 派工期間仍留存於 ready 可重派，並可再次觸發派工
        res_redispatch = client.post(f"/api/backlog/{item_id}/dispatch", headers=headers)
        assert res_redispatch.status_code == 200
        assert res_redispatch.json()["item"]["status"] == "ready"
        res_del = client.delete(f"/api/backlog/{item_id}", headers=headers)
        assert res_del.status_code == 200
        assert res_del.json()["items"] == []
        assert res_del.json()["pending_count"] == 0


def test_backlog_cli_workflow(tmp_path: Path):
    db_file = tmp_path / "cli_backlog.db"
    script = Path(__file__).resolve().parent.parent / "scripts" / "backlog_cli.py"

    out_add = subprocess.check_output(
        [
            sys.executable,
            str(script),
            "--db",
            str(db_file),
            "add",
            "--title",
            "清理過期暫存影像",
            "--project",
            "personal-assistant",
            "--context",
            "每日凌晨自動清理 7 天前截圖",
        ],
        text=True,
    )
    assert "清理過期暫存影像" in out_add

    out_list = subprocess.check_output(
        [sys.executable, str(script), "--db", str(db_file), "list"],
        text=True,
    )
    assert "@personal-assistant" in out_list
    item_id = out_list.split("]")[0].lstrip("[")
    out_get = subprocess.check_output(
        [sys.executable, str(script), "--db", str(db_file), "get", item_id],
        text=True,
    )
    assert item_id in out_get
    assert "@personal-assistant" in out_get
    assert "清理過期暫存影像" in out_get
    assert "每日凌晨自動清理 7 天前截圖" in out_get

    import json as _json
    out_get_json = subprocess.check_output(
        [sys.executable, str(script), "--db", str(db_file), "get", item_id, "--json"],
        text=True,
    )
    parsed_get = _json.loads(out_get_json)
    assert parsed_get["status"] == "ok"
    assert parsed_get["item"]["id"] == item_id
    assert parsed_get["item"]["context"] == "每日凌晨自動清理 7 天前截圖"

    res_missing = subprocess.run(
        [sys.executable, str(script), "--db", str(db_file), "get", "nonexistent-id"],
        capture_output=True,
        text=True,
    )
    assert res_missing.returncode != 0

    subprocess.check_call(
        [sys.executable, str(script), "--db", str(db_file), "done", item_id]
    )
    assert store.count_pending_backlog(db_path=db_file) == 0


def test_backlog_tri_state_lifecycle_and_counts(tmp_path: Path):
    db_file = tmp_path / "tri_state.db"

    it_pending = store.add_backlog_item(
        title="三態待整理提案",
        project="personal-assistant",
        context="初步想法",
        db_path=db_file,
    )
    it_refining = store.add_backlog_item(
        title="三態討論中提案",
        project="personal-assistant",
        context="正在收斂取捨",
        db_path=db_file,
    )
    it_ready = store.add_backlog_item(
        title="三態可派工提案",
        project="personal-assistant",
        context="## 目標\n完成規格收斂與驗收條件",
        db_path=db_file,
    )

    # 推進狀態：pending -> refining -> ready
    u_refining = store.update_backlog_item(it_refining["id"], status="refining", db_path=db_file)
    assert u_refining is not None and u_refining["status"] == "refining"
    u_ready = store.update_backlog_item(it_ready["id"], status="ready", db_path=db_file)
    assert u_ready is not None and u_ready["status"] == "ready"

    # count_pending_backlog 與 list_backlog_items(status="pending") 應涵蓋三態活躍提案
    assert store.count_pending_backlog(db_path=db_file) == 3
    active_items = store.list_backlog_items(status="pending", db_path=db_file)
    assert len(active_items) == 3
    assert {it["id"] for it in active_items} == {it_pending["id"], it_refining["id"], it_ready["id"]}

    # 單一狀態精準過濾
    assert [it["id"] for it in store.list_backlog_items(status="refining", db_path=db_file)] == [it_refining["id"]]
    assert [it["id"] for it in store.list_backlog_items(status="ready", db_path=db_file)] == [it_ready["id"]]

    # build_dispatch_prompt 預設回傳精簡 ID 路由提示詞，include_context=True 保留完整規格
    prompt = store.build_dispatch_prompt(u_ready)
    assert u_ready["id"] in prompt
    assert "worker_cli.py" in prompt
    assert "## 目標" not in prompt
    assert "完成規格收斂與驗收條件" not in prompt

    full_prompt = store.build_dispatch_prompt(u_ready, include_context=True)
    assert "## 目標" in full_prompt
    assert "完成規格收斂與驗收條件" in full_prompt
    # 派工後維持 ready 狀態且仍計入活躍計數，僅完工後才轉為 completed 並扣除
    dispatched_tri = store.mark_backlog_dispatched(it_ready["id"], task_id="herdr-tri", db_path=db_file)
    assert dispatched_tri is not None
    assert dispatched_tri["status"] == "ready"
    assert dispatched_tri["dispatch_task_id"] == "herdr-tri"
    assert store.count_pending_backlog(db_path=db_file) == 3

    completed_tri = store.record_auto_dispatch_success(it_ready["id"], db_path=db_file)
    assert completed_tri is not None
    assert completed_tri["status"] == "completed"
    assert completed_tri["dispatch_task_id"] == ""
    assert store.count_pending_backlog(db_path=db_file) == 2
    # CLI update --status 支援
    script = Path(__file__).resolve().parent.parent / "scripts" / "backlog_cli.py"
    subprocess.check_call([
        sys.executable, str(script), "--db", str(db_file),
        "update", it_pending["id"], "--status", "ready", "--context", "## 目標\nCLI 升級測試"
    ])
    refreshed = store.get_backlog_item(it_pending["id"], db_path=db_file)
    assert refreshed is not None
    assert refreshed["status"] == "ready"
    assert "## 目標" in refreshed["context"]


def test_backlog_newline_normalization(tmp_path: Path):
    db_file = tmp_path / "norm_backlog.db"

    created = store.add_backlog_item(
        title="第一行標題\\n第二行標題",
        project="personal-assistant",
        context="## 目標\\r\\n- 條列一\\n- 條列二",
        source_query="原始需求\\n補充說明",
        db_path=db_file,
    )
    assert created["title"] == "第一行標題\n第二行標題"
    assert created["context"] == "## 目標\n- 條列一\n- 條列二"
    assert created["source_query"] == "原始需求\n補充說明"
    assert "\\n" not in created["context"]

    updated = store.update_backlog_item(
        created["id"],
        title="更新標題\\r\\n副標",
        context="### 驗收標準\\n1. 第一點\\r\\n2. 第二點",
        db_path=db_file,
    )
    assert updated is not None
    assert updated["title"] == "更新標題\n副標"
    assert updated["context"] == "### 驗收標準\n1. 第一點\n2. 第二點"
    assert "\\n" not in updated["context"]


def test_backlog_inbox_and_closed_filters(tmp_path: Path):
    db_file = tmp_path / "filter_backlog.db"

    it_pending = store.add_backlog_item(title="待整理項目", project="general", db_path=db_file)
    it_refining = store.add_backlog_item(title="討論中項目", project="general", db_path=db_file)
    it_ready = store.add_backlog_item(title="可派工項目", project="general", db_path=db_file)
    it_legacy_dispatched = store.add_backlog_item(title="舊版已派工相容項目", project="general", db_path=db_file)
    it_completed = store.add_backlog_item(title="已完成項目", project="general", db_path=db_file)
    it_archived = store.add_backlog_item(title="已封存項目", project="general", db_path=db_file)

    store.update_backlog_item(it_refining["id"], status="refining", db_path=db_file)
    store.update_backlog_item(it_ready["id"], status="ready", db_path=db_file)
    # 傳入舊狀態 dispatched 應自動相容轉為 ready
    compat_item = store.update_backlog_item(it_legacy_dispatched["id"], status="dispatched", db_path=db_file)
    assert compat_item is not None and compat_item["status"] == "ready"
    store.update_backlog_item(it_completed["id"], status="completed", db_path=db_file)
    store.archive_backlog_item(it_archived["id"], db_path=db_file)

    inbox_items = store.list_backlog_items(status="inbox", db_path=db_file)
    assert [it["id"] for it in inbox_items] == [it_pending["id"]]

    closed_items = store.list_backlog_items(status="closed", db_path=db_file)
    assert {it["id"] for it in closed_items} == {
        it_completed["id"],
        it_archived["id"],
    }
    active_items = store.list_backlog_items(status="pending", db_path=db_file)
    assert {it["id"] for it in active_items} == {
        it_pending["id"],
        it_refining["id"],
        it_ready["id"],
        it_legacy_dispatched["id"],
    }

def test_backlog_stage_counts_and_api_limit_independence(tmp_path: Path):
    db_file = tmp_path / "stage_counts.db"

    assert store.count_backlog_by_stage(db_path=db_file) == {
        "inbox": 0,
        "pending": 0,
        "refining": 0,
        "ready": 0,
        "closed": 0,
    }

    p1 = store.add_backlog_item(title="待整理 1", db_path=db_file)
    p2 = store.add_backlog_item(title="待整理 2", db_path=db_file)
    r1 = store.add_backlog_item(title="討論中 1", db_path=db_file)
    y1 = store.add_backlog_item(title="可派工 1", db_path=db_file)
    c1 = store.add_backlog_item(title="已封存 1", db_path=db_file)

    store.update_backlog_item(r1["id"], status="refining", db_path=db_file)
    store.update_backlog_item(y1["id"], status="ready", db_path=db_file)
    store.archive_backlog_item(c1["id"], db_path=db_file)

    assert store.count_backlog_by_stage(db_path=db_file) == {
        "inbox": 2,
        "pending": 2,
        "refining": 1,
        "ready": 1,
        "closed": 1,
    }
    assert store.count_pending_backlog(db_path=db_file) == 4

    client = TestClient(main.app)
    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ):
        headers = {"X-Agent-Key": "test-secret-key"}

        # 低 limit=1 時仍回傳資料庫各階段完整總筆數
        res_get = client.get("/api/backlog?status=inbox&limit=1", headers=headers)
        assert res_get.status_code == 200
        body_get = res_get.json()
        assert len(body_get["items"]) == 1
        assert body_get["pending_count"] == 4
        assert body_get["counts"] == {
            "inbox": 2,
            "pending": 2,
            "refining": 1,
            "ready": 1,
            "closed": 1,
        }

        # POST / PATCH / dispatch / DELETE 皆同步回傳最新 counts
        res_post = client.post(
            "/api/backlog",
            json={"title": "待整理 3", "project": "personal-assistant"},
            headers=headers,
        )
        assert res_post.status_code == 200
        p3_id = res_post.json()["item"]["id"]
        assert res_post.json()["counts"]["inbox"] == 3

        res_patch = client.patch(
            f"/api/backlog/{p2['id']}",
            json={"status": "refining"},
            headers=headers,
        )
        assert res_patch.status_code == 200
        assert res_patch.json()["counts"]["inbox"] == 2
        assert res_patch.json()["counts"]["refining"] == 2

        res_disp = client.post(f"/api/backlog/{y1['id']}/dispatch", headers=headers)
        assert res_disp.status_code == 200
        assert res_disp.json()["item"]["status"] == "ready"
        assert res_disp.json()["counts"]["ready"] == 1
        assert res_disp.json()["counts"]["closed"] == 1
        res_del = client.delete(f"/api/backlog/{p3_id}", headers=headers)
        assert res_del.status_code == 200
        assert res_del.json()["counts"]["inbox"] == 1


def test_backlog_auto_dispatch_config_pin_and_circuit_breaker(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    import sqlite3

    db_file = tmp_path / "auto_dispatch.db"

    # 模擬舊版 schema 並驗證自動遷移
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE backlog_items (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT 'general',
            context TEXT NOT NULL DEFAULT '',
            source_query TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            dispatch_task_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO backlog_items VALUES ('legacy1', '舊版提案一', 'personal-assistant', '', '', 'ready', '', '2026-12-01T10:00:00+08:00', '2026-12-01T10:00:00+08:00')"
    )
    conn.execute(
        "INSERT INTO backlog_items VALUES ('legacy2', '舊版提案二', 'personal-assistant', '', '', 'ready', '', '2026-12-01T11:00:00+08:00', '2026-12-01T11:00:00+08:00')"
    )
    conn.commit()
    conn.close()

    # 預設先進先出（legacy1 較早）
    first = store.select_next_auto_dispatch_item(db_path=db_file)
    assert first is not None
    assert first["id"] == "legacy1"
    assert first["pinned"] is False

    # 置頂 legacy2 後應優先插隊
    pinned_item = store.update_backlog_item("legacy2", pinned=True, db_path=db_file)
    assert pinned_item is not None
    assert pinned_item["pinned"] is True
    next_pick = store.select_next_auto_dispatch_item(db_path=db_file)
    assert next_pick is not None
    assert next_pick["id"] == "legacy2"

    # 失敗熔斷：預設上限 2 次，第 1 次維持 ready，第 2 次退回 refining
    f1 = store.record_auto_dispatch_failure("legacy2", db_path=db_file)
    assert f1 is not None
    assert f1["auto_retry_count"] == 1
    assert f1["status"] == "ready"
    assert f1["circuit_broken"] is False

    f2 = store.record_auto_dispatch_failure("legacy2", db_path=db_file)
    assert f2 is not None
    assert f2["auto_retry_count"] == 2
    assert f2["status"] == "refining"
    assert f2["circuit_broken"] is True

    # legacy2 退回 refining 後，下一筆應輪到 legacy1
    after_cb = store.select_next_auto_dispatch_item(db_path=db_file)
    assert after_cb is not None
    assert after_cb["id"] == "legacy1"

    # AND 邏輯時間規則測試：必須同時滿足「對話閒置 >= idle_minutes」且「任務冷卻 >= cooldown_minutes」
    tz = timezone(timedelta(hours=8))
    base_t = datetime(2026, 12, 5, 12, 0, 0, tzinfo=tz)
    cfg = store.update_auto_dispatch_config(
        {
            "enabled": True,
            "cooldown_minutes": 60,
            "idle_minutes": 30,
            "last_auto_finish_at": base_t.isoformat(),
            "last_user_chat_at": "",
        },
        db_path=db_file,
    )
    # 無新對話紀錄：45m 未滿 60m 冷卻 -> 不觸發；61m 滿 60m -> 觸發
    assert store.evaluate_auto_dispatch_timing(cfg, now=base_t + timedelta(minutes=45))["ready"] is False
    assert store.evaluate_auto_dispatch_timing(cfg, now=base_t + timedelta(minutes=61))["ready"] is True

    # 有新對話於完工後 5 分鐘插入：完工後 36 分鐘（對話已閒置 31m >= 30m，但冷卻僅 36m < 60m）-> 仍需等待冷卻滿 60m！
    cfg_chat_early = dict(cfg, last_user_chat_at=(base_t + timedelta(minutes=5)).isoformat())
    res_wait_cd = store.evaluate_auto_dispatch_timing(cfg_chat_early, now=base_t + timedelta(minutes=36))
    assert res_wait_cd["ready"] is False
    assert "waiting_cooldown" in res_wait_cd["reason"]
    res_both_ok_1 = store.evaluate_auto_dispatch_timing(cfg_chat_early, now=base_t + timedelta(minutes=61))
    assert res_both_ok_1["ready"] is True

    # 若對話於完工後 50 分鐘才插入（例如剛結束對話）：完工後 61 分鐘（冷卻已滿 61m >= 60m，但對話僅閒置 11m < 30m）-> 必須等對話閒置滿 30m！
    cfg_chat_late = dict(cfg, last_user_chat_at=(base_t + timedelta(minutes=50)).isoformat())
    res_wait_idle = store.evaluate_auto_dispatch_timing(cfg_chat_late, now=base_t + timedelta(minutes=61))
    assert res_wait_idle["ready"] is False
    assert "waiting_idle" in res_wait_idle["reason"]
    res_both_ok_2 = store.evaluate_auto_dispatch_timing(cfg_chat_late, now=base_t + timedelta(minutes=81))
    assert res_both_ok_2["ready"] is True
    # 驗證在 ready 狀態下重複派工（mark_backlog_dispatched）不會重置既有 auto_retry_count 失敗熔斷計數
    r_keep = store.add_backlog_item(title="重派保留失敗次數", project="personal-assistant", db_path=db_file)
    store.update_backlog_item(r_keep["id"], status="ready", db_path=db_file)
    store.record_auto_dispatch_failure(r_keep["id"], max_failures=3, db_path=db_file)
    store.record_auto_dispatch_failure(r_keep["id"], max_failures=3, db_path=db_file)
    assert store.get_backlog_item(r_keep["id"], db_path=db_file)["auto_retry_count"] == 2
    redispatched = store.mark_backlog_dispatched(r_keep["id"], task_id="worker-retry-keep", db_path=db_file)
    assert redispatched is not None
    assert redispatched["status"] == "ready"
    assert redispatched["auto_retry_count"] == 2

def test_auto_backlog_dispatcher_cycle_and_api(tmp_path: Path):
    from scripts import auto_backlog_dispatcher as disp

    db_file = tmp_path / "cycle.db"
    a1 = store.add_backlog_item(title="一般任務", project="personal-assistant", db_path=db_file)
    a2 = store.add_backlog_item(title="置頂任務", project="personal-assistant", db_path=db_file)
    store.update_backlog_item(a1["id"], status="ready", db_path=db_file)
    store.update_backlog_item(a2["id"], status="ready", pinned=True, db_path=db_file)

    class FakeQuota:
        def __init__(self, p5: float, p7: float):
            self.p5 = p5
            self.p7 = p7

        def get_quota_summary(self, force_refresh: bool = False):
            return {
                "gemini": {
                    "rolling_5h": {"remaining_pct": self.p5},
                    "weekly_7d": {"remaining_pct": self.p7},
                }
            }

    with patch.object(disp.settings, "DATA_DIR", tmp_path):
        # 預設關閉不觸發
        r_off = disp.run_auto_dispatch_cycle(db_path=db_file, quota_service=FakeQuota(90.0, 90.0), live_agents=[])
        assert r_off["triggered"] is False
        assert r_off["reason"] == "disabled"

        store.update_auto_dispatch_config({"enabled": True, "min_5h_pct": 50.0, "min_7d_pct": 50.0}, db_path=db_file)

        # 額度不足（<= 50%）不觸發
        r_low = disp.run_auto_dispatch_cycle(db_path=db_file, quota_service=FakeQuota(50.0, 80.0), live_agents=[])
        assert r_low["triggered"] is False
        assert "quota_below_threshold" in r_low["reason"]

        # Herdr 忙碌不觸發
        r_busy = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            quota_service=FakeQuota(85.0, 85.0),
            live_agents=[{"agent": "w1", "agent_status": "working"}],
        )
        assert r_busy["triggered"] is False
        assert "herdr_agent_working" in r_busy["reason"]

        # 條件全滿足 -> 優先挑選置頂的 a2 派工
        dispatched_calls = []

        def fake_dispatch(item, cwd):
            dispatched_calls.append((item["id"], str(cwd)))
            return {"success": True, "agent": "auto-worker-01"}

        r_ok = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            quota_service=FakeQuota(85.0, 85.0),
            dispatcher_fn=fake_dispatch,
            live_agents=[],
        )
        assert r_ok["triggered"] is True
        assert r_ok["item"]["id"] == a2["id"]
        assert r_ok["agent"] == "auto-worker-01"
        assert len(dispatched_calls) == 1

        # 模擬完工寫入 herdr_history.json，下輪巡檢應標記 completed 並進入冷卻
        (tmp_path / "herdr_history.json").write_text(
            '[{"agent": "auto-worker-01", "status": "archived", "question": "✅ 驗收通過"}]',
            encoding="utf-8",
        )
        r_after = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            quota_service=FakeQuota(85.0, 85.0),
            dispatcher_fn=fake_dispatch,
            live_agents=[],
        )
        assert r_after["reconciled"]["state"] == "completed"
        assert r_after["triggered"] is False
        assert "waiting_cooldown" in r_after["reason"]
        assert store.get_backlog_item(a2["id"], db_path=db_file)["status"] == "completed"
    # REST API 端點驗證
    client = TestClient(main.app)
    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ):
        headers = {"X-Agent-Key": "test-secret-key"}
        res_cfg = client.get("/api/backlog/auto-dispatch", headers=headers)
        assert res_cfg.status_code == 200
        assert res_cfg.json()["config"]["enabled"] is True

        res_patch_cfg = client.patch(
            "/api/backlog/auto-dispatch",
            json={"min_5h_pct": 65, "idle_minutes": 20, "cooldown_minutes": 45, "max_failures": 3},
            headers=headers,
        )
        assert res_patch_cfg.status_code == 200
        cfg_body = res_patch_cfg.json()["config"]
        assert cfg_body["min_5h_pct"] == 65.0
        assert cfg_body["idle_minutes"] == 20
        assert cfg_body["cooldown_minutes"] == 45
        assert cfg_body["max_failures"] == 3

        res_pin = client.patch(f"/api/backlog/{a1['id']}/pin", json={"pinned": True}, headers=headers)
        assert res_pin.status_code == 200
        assert res_pin.json()["item"]["pinned"] is True


def test_nightly_idle_draft_tracks_dedup_cap_and_refining_lock(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    import json
    from scripts import auto_backlog_dispatcher as disp
    db_file = tmp_path / "nightly_draft.db"
    tz = timezone(timedelta(hours=8))
    night_now = datetime(2026, 12, 6, 2, 30, 0, tzinfo=tz)
    day_now = datetime(2026, 12, 6, 14, 30, 0, tzinfo=tz)

    class FakeQuota:
        def __init__(self, p5: float, p7: float):
            self.p5 = p5
            self.p7 = p7

        def get_quota_summary(self, force_refresh: bool = False):
            return {
                "gemini": {
                    "rolling_5h": {"remaining_pct": self.p5},
                    "weekly_7d": {"remaining_pct": self.p7},
                }
            }

    ready_item = store.add_backlog_item(title="既定可派工任務", project="personal-assistant", db_path=db_file)
    store.update_backlog_item(ready_item["id"], status="ready", db_path=db_file)
    pending_item = store.add_backlog_item(
        title="支援語音指令批次匯入",
        project="personal-assistant",
        context="初步點子",
        db_path=db_file,
    )

    store.update_auto_dispatch_config(
        {
            "enabled": True,
            "nightly_draft_enabled": True,
            "nightly_start_hour": 0,
            "nightly_end_hour": 7,
            "nightly_max_new_per_night": 2,
            "min_5h_pct": 50.0,
            "min_7d_pct": 50.0,
        },
        db_path=db_file,
    )

    draft_calls = []

    def fake_draft_dispatch(track, prompt, cwd, item):
        draft_calls.append((track, prompt, item["id"] if item else ""))
        return {"success": True, "agent": f"draft-agent-{len(draft_calls)}"}

    with patch.object(disp.settings, "DATA_DIR", tmp_path):
        impl_calls = []

        def fake_impl_dispatch(item, cwd):
            impl_calls.append(item["id"])
            return {"success": True, "agent": "impl-worker-01"}

        r_ready_first = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now,
            quota_service=FakeQuota(90.0, 90.0),
            dispatcher_fn=fake_impl_dispatch,
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert r_ready_first["triggered"] is True
        assert r_ready_first["item"]["id"] == ready_item["id"]
        assert draft_calls == []

        store.record_auto_dispatch_success(
            ready_item["id"],
            finished_at=(night_now - timedelta(minutes=90)).isoformat(),
            db_path=db_file,
        )

        # 取消夜間時段限制後，白天閒置且配額充裕時亦應觸發草擬循環
        r_day = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=day_now,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert r_day["triggered"] is True
        assert r_day["mode"] == "nightly_draft"
        assert r_day["track"] == "track_a"
        # 重置草擬狀態以接續測試同日夜間軌道 A
        store.update_auto_dispatch_config({"active_draft_mode": "", "active_draft_item_id": "", "active_draft_agent": ""}, db_path=db_file)
        draft_calls.clear()
        r_track_a = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert r_track_a["triggered"] is True
        assert r_track_a["mode"] == "nightly_draft"
        assert r_track_a["track"] == "track_a"
        assert r_track_a["agent"] == "draft-agent-1"
        assert "絕對禁止" in draft_calls[-1][1]

        (tmp_path / "herdr_history.json").write_text(
            json.dumps([{
                "agent": "draft-agent-1",
                "status": "archived",
                "question": (
                    "```json\n"
                    + json.dumps({
                        "proposals": [{
                            "item_id": pending_item["id"],
                            "project": "personal-assistant",
                            "title": "支援語音指令批次匯入（四要素規格）",
                            "context": (
                                "## 目標\n補齊批次解析\n\n"
                                "## 已定案決策（草擬建議）\n1. 單次上限 10 筆\n\n"
                                "## 排除範圍 (Out of Scope)\n- 不動語音串流\n\n"
                                "## 驗收標準 (DoD)\n1. pytest 通過"
                            ),
                        }]
                    }, ensure_ascii=False)
                    + "\n```"
                ),
            }], ensure_ascii=False),
            encoding="utf-8",
        )
        night_reconcile_1 = night_now + timedelta(minutes=5)
        r_rec_1 = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_reconcile_1,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        refreshed_pending = store.get_backlog_item(pending_item["id"], db_path=db_file)
        assert refreshed_pending is not None
        assert refreshed_pending["status"] == "refining"
        assert refreshed_pending["project"] == "personal-assistant"
        assert "## 目標" in refreshed_pending["context"]
        assert "waiting_cooldown" in r_rec_1["reason"]

        night_later = night_reconcile_1 + timedelta(minutes=65)
        r_track_b = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_later,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert r_track_b["triggered"] is True
        assert r_track_b["track"] == "track_b"

        (tmp_path / "herdr_history.json").write_text(
            json.dumps([{
                "agent": "draft-agent-2",
                "status": "archived",
                "question": (
                    "```json\n"
                    + json.dumps({
                        "proposals": [
                            {"project": "personal-assistant", "title": "支援語音指令批次匯入（四要素規格）", "context": "重複提案"},
                            {
                                "project": "personal-assistant",
                                "title": "補齊歷史檢索 FTS5 索引損毀自動重建",
                                "context": "## 目標\n自動修復 FTS5\n\n## 已定案決策\n1. 偵測損毀自動重建\n\n## 排除範圍\n- 不改動資料表結構\n\n## 驗收標準\n1. pytest 通過",
                            },
                            {
                                "project": "gemini-ai-gateway",
                                "title": "新增多帳號 429 退避熔斷指標匯出",
                                "context": "## 目標\n匯出指標\n\n## 已定案決策\n1. 新增 Prometheus 計數器\n\n## 排除範圍\n- 不改動排隊演算法\n\n## 驗收標準\n1. pytest 通過",
                            },
                            {
                                "project": "personal-assistant",
                                "title": "第三筆超出單夜上限提案",
                                "context": "## 目標\n應被上限截斷\n\n## 已定案決策\n1. 截斷\n\n## 排除範圍\n- 無\n\n## 驗收標準\n1. pytest 通過",
                            },
                        ]
                    }, ensure_ascii=False)
                    + "\n```"
                ),
            }], ensure_ascii=False),
            encoding="utf-8",
        )
        night_reconcile_2 = night_later + timedelta(minutes=5)
        night_later_2 = night_reconcile_2 + timedelta(minutes=65)
        disp.reconcile_active_auto_dispatch(db_path=db_file, live_agents=[], now=night_reconcile_2)
        r_quota_full = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_later_2,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert r_quota_full["triggered"] is False
        assert r_quota_full["reason"] == "nightly_new_proposal_quota_exhausted"
        assert store.list_backlog_items(status="ready", db_path=db_file) == []
        refining_items = store.list_backlog_items(status="refining", db_path=db_file)
        refining_titles = {it["title"] for it in refining_items}
        assert "支援語音指令批次匯入（四要素規格）" in refining_titles
        assert "補齊歷史檢索 FTS5 索引損毀自動重建" in refining_titles
        assert "新增多帳號 429 退避熔斷指標匯出" in refining_titles
        assert "第三筆超出單夜上限提案" not in refining_titles


def test_extract_verify_commands_and_worktree_dispatch_wiring(tmp_path: Path):
    import backlog_store as store
    import scripts.auto_backlog_dispatcher as disp

    spec_text = (
        "## 目標\n實作驗證解析\n\n"
        "## 驗收標準 (DoD)\n"
        "1. 執行 `PYTHONPATH=. uv run pytest tests/test_backlog.py` 通過\n"
        "2. 執行 `ruff check backlog_store.py` 無警告\n"
        "3. 禁止執行 `rm -rf /tmp/foo` 或 `git push origin main`\n"
    )
    cmds = store.extract_verify_commands_from_spec(spec_text)
    assert cmds == [
        "PYTHONPATH=. uv run pytest tests/test_backlog.py",
        "ruff check backlog_store.py",
    ]

    item = {
        "id": "abcdef123456",
        "title": "測試 Worktree 隔離派工",
        "project": "personal-assistant",
        "context": spec_text,
    }
    with patch("scripts.herdr_coordinator.spawn_and_dispatch", return_value={"success": True, "agent": "auto-abcdef"}) as mock_spawn:
        res = disp._spawn_dispatch_for_item(item, tmp_path)
    assert res["success"] is True
    assert mock_spawn.call_args.kwargs["use_worktree"] is True
    assert mock_spawn.call_args.kwargs["worktree_slug"] == "backlog-abcdef"
    assert "## 驗收標準 (DoD)" in (mock_spawn.call_args.kwargs["criteria"] or "")
    assert "## 驗收標準 (DoD)" in (mock_spawn.call_args.kwargs["prompt"] or "")
    assert "abcdef123456" in (mock_spawn.call_args.kwargs["prompt"] or "")

def test_backlog_dual_timestamp_sorting_modes(tmp_path: Path):
    import sqlite3

    db_file = tmp_path / "sort_backlog.db"

    r_old_created_new_updated = store.add_backlog_item(
        title="最早建立但最新修改", project="personal-assistant", db_path=db_file
    )
    r_mid_created_mid_updated = store.add_backlog_item(
        title="中間建立中間修改", project="personal-assistant", db_path=db_file
    )
    r_new_created_old_updated = store.add_backlog_item(
        title="最新建立但最舊修改", project="personal-assistant", db_path=db_file
    )
    r_pinned = store.add_backlog_item(
        title="置頂項目", project="personal-assistant", db_path=db_file
    )

    for item in (
        r_old_created_new_updated,
        r_mid_created_mid_updated,
        r_new_created_old_updated,
        r_pinned,
    ):
        store.update_backlog_item(
            item["id"],
            status="ready",
            pinned=(item["id"] == r_pinned["id"]),
            db_path=db_file,
        )

    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute(
            "UPDATE backlog_items SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-12-01T10:00:00+08:00", "2026-12-05T10:00:00+08:00", r_old_created_new_updated["id"]),
        )
        conn.execute(
            "UPDATE backlog_items SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-12-02T10:00:00+08:00", "2026-12-04T10:00:00+08:00", r_mid_created_mid_updated["id"]),
        )
        conn.execute(
            "UPDATE backlog_items SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-12-03T10:00:00+08:00", "2026-12-03T10:00:00+08:00", r_new_created_old_updated["id"]),
        )
        conn.execute(
            "UPDATE backlog_items SET created_at = ?, updated_at = ? WHERE id = ?",
            ("2026-11-30T10:00:00+08:00", "2026-12-01T10:00:00+08:00", r_pinned["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    # 預設（updated_at）：pinned 優先，其餘依 updated_at 由新到舊
    ready_default = store.list_backlog_items(status="ready", db_path=db_file)
    assert [it["id"] for it in ready_default] == [
        r_pinned["id"],
        r_old_created_new_updated["id"],
        r_mid_created_mid_updated["id"],
        r_new_created_old_updated["id"],
    ]

    # 切換為 created_at：pinned 優先，其餘依 created_at 由新到舊
    ready_created = store.list_backlog_items(status="ready", sort_by="created_at", db_path=db_file)
    assert [it["id"] for it in ready_created] == [
        r_pinned["id"],
        r_new_created_old_updated["id"],
        r_mid_created_mid_updated["id"],
        r_old_created_new_updated["id"],
    ]

    # 驗證 REST API /api/backlog sort_by 參數（預設與 created_at）
    client = TestClient(main.app)
    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ):
        headers = {"X-Agent-Key": "test-secret-key"}
        res_default = client.get("/api/backlog?status=ready", headers=headers)
        assert res_default.status_code == 200
        assert [it["id"] for it in res_default.json()["items"]] == [
            r_pinned["id"],
            r_old_created_new_updated["id"],
            r_mid_created_mid_updated["id"],
            r_new_created_old_updated["id"],
        ]

        res_created = client.get("/api/backlog?status=ready&sort_by=created_at", headers=headers)
        assert res_created.status_code == 200
        assert [it["id"] for it in res_created.json()["items"]] == [
            r_pinned["id"],
            r_new_created_old_updated["id"],
            r_mid_created_mid_updated["id"],
            r_old_created_new_updated["id"],
        ]


def test_role_profiles_persistence_and_api_backward_compatibility(tmp_path: Path):
    import backlog_store as store
    import main

    db_file = tmp_path / "role_profiles.db"

    # 1. 預設四組角色設定
    cfg0 = store.get_auto_dispatch_config(db_path=db_file)
    assert set(cfg0["role_profiles"].keys()) == {"coding", "research", "general", "reviewer"}
    assert cfg0["role_profiles"]["coding"] == {
        "engine": "omp",
        "model": "Gemini-GW-LB/gemini-4-hydrogen",
        "thinking": "med",
    }
    assert cfg0["role_profiles"]["reviewer"] == {
        "engine": "omp",
        "model": "Gemini-GW-LB/gemini-4-neon",
        "thinking": "low",
    }
    assert store.get_role_profile("backlog", db_path=db_file) == cfg0["role_profiles"]["coding"]

    # 2. 更新 role_profiles 與正規化 thinking/engine
    updated = store.update_auto_dispatch_config(
        {
            "role_profiles": {
                "coding": {"engine": "agy", "model": "claude", "thinking": "high"},
                "reviewer": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-hydrogen", "thinking": "medium"},
            }
        },
        db_path=db_file,
    )
    assert updated["role_profiles"]["coding"] == {"engine": "agy", "model": "claude", "thinking": "high"}
    assert updated["role_profiles"]["reviewer"] == {
        "engine": "omp",
        "model": "Gemini-GW-LB/gemini-4-hydrogen",
        "thinking": "med",
    }
    assert updated["engine"] == "agy"
    assert updated["model"] == "claude"

    # 3. REST API GET/PATCH /api/backlog/auto-dispatch 讀寫驗證
    client = TestClient(main.app)
    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ):
        headers = {"X-Agent-Key": "test-secret-key"}
        get_res = client.get("/api/backlog/auto-dispatch", headers=headers)
        assert get_res.status_code == 200
        body = get_res.json()["config"]
        assert body["role_profiles"]["coding"]["engine"] == "agy"
        assert body["role_profiles"]["coding"]["thinking"] == "high"

        patch_res = client.patch(
            "/api/backlog/auto-dispatch",
            headers=headers,
            json={
                "role_profiles": {
                    "research": {"engine": "agy", "model": "argon", "thinking": "high"},
                }
            },
        )
        assert patch_res.status_code == 200
        patched_cfg = patch_res.json()["config"]
        assert patched_cfg["role_profiles"]["research"] == {
            "engine": "agy",
            "model": "argon",
            "thinking": "high",
        }
        assert patched_cfg["role_profiles"]["coding"]["engine"] == "agy"


def test_auto_dispatcher_and_reviewer_use_role_profiles(tmp_path: Path):
    import backlog_store as store
    import scripts.auto_backlog_dispatcher as disp
    import scripts.herdr_coordinator as hc

    db_file = tmp_path / "dispatch_role_profiles.db"
    store.update_auto_dispatch_config(
        {
            "enabled": True,
            "role_profiles": {
                "coding": {"engine": "agy", "model": "claude", "thinking": "high"},
                "reviewer": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-hydrogen", "thinking": "high"},
            },
        },
        db_path=db_file,
    )
    cfg = store.get_auto_dispatch_config(db_path=db_file)
    eng, mod, th = disp.resolve_target_role_profile(cfg, role="coding")
    assert (eng, mod, th) == ("agy", "claude", "high")

    class FakeQuota:
        def get_quota_summary(self, force_refresh: bool = False):
            return {
                "gemini": {"rolling_5h": {"remaining_pct": 10.0}, "weekly_7d": {"remaining_pct": 10.0}},
                "third_party": {"rolling_5h": {"remaining_pct": 85.0}, "weekly_7d": {"remaining_pct": 80.0}},
            }

    r5, r7, src = disp.resolve_quota_for_target(FakeQuota(), eng, mod)
    assert (r5, r7, src) == (85.0, 80.0, "agy:third_party")

    with patch.object(store, "DEFAULT_BACKLOG_DB_PATH", db_file), patch.dict(
        os.environ, {"HERDR_REVIEW_ENGINE": "", "HERDR_REVIEW_MODEL": "", "HERDR_REVIEW_THINKING": ""}, clear=False
    ):
        rev = hc._resolve_reviewer_profile()
        assert rev == {
            "engine": "omp",
            "model": "Gemini-GW-LB/gemini-4-hydrogen:high",
            "thinking": "high",
        }
