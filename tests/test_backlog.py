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
    assert dispatched["status"] == "dispatched"
    assert dispatched["dispatch_task_id"] == "herdr-01"
    assert store.count_pending_backlog(db_path=db_file) == 1

    prompt = store.build_dispatch_prompt(dispatched)
    assert "@market-ticker" in prompt
    assert "重構行情快取鎖機制" in prompt
    assert "高併發輪詢時需避免阻塞主執行緒" in prompt

    archived = store.archive_backlog_item(item2["id"], db_path=db_file)
    assert archived is not None
    assert archived["status"] == "archived"
    assert store.count_pending_backlog(db_path=db_file) == 0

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
        assert disp_data["item"]["status"] == "dispatched"
        assert disp_data["pending_count"] == 0
        assert "@personal-assistant" in disp_data["dispatch_prompt"]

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

    # build_dispatch_prompt 保留結構化標題
    prompt = store.build_dispatch_prompt(u_ready)
    assert "## 目標" in prompt
    assert "完成規格收斂與驗收條件" in prompt

    # 派工後自活躍計數扣除
    store.mark_backlog_dispatched(it_ready["id"], task_id="herdr-tri", db_path=db_file)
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
    it_dispatched = store.add_backlog_item(title="已派工項目", project="general", db_path=db_file)
    it_completed = store.add_backlog_item(title="已完成項目", project="general", db_path=db_file)
    it_archived = store.add_backlog_item(title="已封存項目", project="general", db_path=db_file)

    store.update_backlog_item(it_refining["id"], status="refining", db_path=db_file)
    store.update_backlog_item(it_ready["id"], status="ready", db_path=db_file)
    store.mark_backlog_dispatched(it_dispatched["id"], task_id="herdr-closed-1", db_path=db_file)
    store.update_backlog_item(it_completed["id"], status="completed", db_path=db_file)
    store.archive_backlog_item(it_archived["id"], db_path=db_file)

    inbox_items = store.list_backlog_items(status="inbox", db_path=db_file)
    assert [it["id"] for it in inbox_items] == [it_pending["id"]]

    closed_items = store.list_backlog_items(status="closed", db_path=db_file)
    assert {it["id"] for it in closed_items} == {
        it_dispatched["id"],
        it_completed["id"],
        it_archived["id"],
    }

    active_items = store.list_backlog_items(status="pending", db_path=db_file)
    assert {it["id"] for it in active_items} == {
        it_pending["id"],
        it_refining["id"],
        it_ready["id"],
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
        assert res_disp.json()["counts"]["ready"] == 0
        assert res_disp.json()["counts"]["closed"] == 2

        res_del = client.delete(f"/api/backlog/{p3_id}", headers=headers)
        assert res_del.status_code == 200
        assert res_del.json()["counts"]["inbox"] == 1
