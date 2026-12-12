from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import backlog_store as store
import scripts.auto_backlog_dispatcher as disp


class FakeQuota:
    def __init__(self, rem_5h: float = 90.0, rem_7d: float = 90.0):
        self._5h = rem_5h
        self._7d = rem_7d

    def get_quota_summary(self, force_refresh: bool = False):
        return {
            "gemini": {
                "rolling_5h": {"remaining_pct": self._5h},
                "weekly_7d": {"remaining_pct": self._7d},
            }
        }


VALID_FOUR_SECTION_SPEC = (
    "## 目標\n"
    "解決夜間規格草擬結案時僅讀取最後一句純文字確認語導致規格遺失的問題（模組：`backlog_store.py`、`scripts/auto_backlog_dispatcher.py`）。\n\n"
    "## 已定案決策（草擬建議）\n"
    "1. 優先讀取 `data/draft_outputs/<item_id>.json` 實體產物檔。\n"
    "2. 若實體檔缺失則由後往前反向搜尋所有 assistant_outputs 回合並強制校驗四要素結構。\n\n"
    "## 排除範圍 (Out of Scope)\n"
    "- 不調整夜間排程時段與每日新增上限。\n\n"
    "## 驗收標準 (DoD)\n"
    "1. **程式與靜態驗證**：執行 `PYTHONPATH=. uv run pytest` 全量測試通過。\n"
    "2. **實機／端點驗證**：模擬 track_a 草擬結案對帳並確認狀態駐留 refining。\n"
    "3. **乾淨交付與資安**：通過零機敏掃描並僅原子提交相關檔案。"
)


def test_validate_draft_proposal_context():
    ok, reason = store.validate_draft_proposal_context(VALID_FOUR_SECTION_SPEC)
    assert ok is True
    assert reason == "ok"

    ok_empty, reason_empty = store.validate_draft_proposal_context("")
    assert ok_empty is False
    assert reason_empty == "empty_context"

    missing_dod = (
        "## 目標\n說明目標\n\n"
        "## 已定案決策\n1. 決策\n\n"
        "## 排除範圍\n- 排除"
    )
    ok_missing, reason_missing = store.validate_draft_proposal_context(missing_dod)
    assert ok_missing is False
    assert reason_missing == "missing_section:驗收標準"

    empty_section = (
        "## 目標\n說明目標\n\n"
        "## 已定案決策\n\n"
        "## 排除範圍\n- 排除\n\n"
        "## 驗收標準\n1. 測試"
    )
    ok_sec, reason_sec = store.validate_draft_proposal_context(empty_section)
    assert ok_sec is False
    assert reason_sec == "empty_section:已定案決策"


def test_nightly_draft_artifact_file_priority_over_closing_reply(tmp_path: Path):
    db_file = tmp_path / "backlog.db"
    item = store.add_backlog_item(
        title="修復夜間草擬結案解析",
        project="general",
        context="原始一句話需求脈絡",
        source_query="夜間草擬測試",
        db_path=db_file,
    )
    night_now = datetime(2026, 12, 7, 2, 0, tzinfo=timezone(timedelta(hours=8)))
    store.update_auto_dispatch_config(
        {
            "enabled": True,
            "nightly_draft_enabled": True,
            "last_user_chat_at": (night_now - timedelta(minutes=60)).isoformat(),
        },
        db_path=db_file,
    )

    captured_prompts = []

    def fake_draft_dispatch(track, prompt, cwd, pending_item):
        captured_prompts.append((track, prompt, pending_item["id"]))
        return {"success": True, "agent": "draft-artifact-agent"}

    with patch.object(disp.settings, "DATA_DIR", tmp_path), patch.object(disp.settings, "BASE_DIR", tmp_path):
        res_dispatch = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now,
            quota_service=FakeQuota(90.0, 90.0),
            draft_dispatcher_fn=fake_draft_dispatch,
            live_agents=[],
        )
        assert res_dispatch["triggered"] is True
        assert res_dispatch["track"] == "track_a"
        expected_artifact = tmp_path / "draft_outputs" / f"{item['id']}.json"
        assert str(expected_artifact.resolve()) in captured_prompts[0][1]

        expected_artifact.parent.mkdir(parents=True, exist_ok=True)
        expected_artifact.write_text(
            json.dumps(
                {
                    "proposals": [
                        {
                            "item_id": item["id"],
                            "project": "personal-assistant",
                            "title": "修復夜間草擬結案解析：實體 JSON 產物檔優先",
                            "context": VALID_FOUR_SECTION_SPEC,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (tmp_path / "herdr_history.json").write_text(
            json.dumps(
                [
                    {
                        "agent": "draft-artifact-agent",
                        "status": "archived",
                        "summary": "已完成夜間規格草擬並寫入指定 JSON 檔，請審閱。",
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        with patch(
            "scripts.herdr_coordinator.read_session_turns",
            return_value={
                "assistant_outputs": ["已完成夜間規格草擬並寫入指定 JSON 檔，請審閱。"],
                "latest_reply": "已完成夜間規格草擬並寫入指定 JSON 檔，請審閱。",
            },
        ):
            rec = disp.reconcile_active_auto_dispatch(
                db_path=db_file,
                live_agents=[],
                now=night_now + timedelta(minutes=5),
            )

        assert rec["state"] == "draft_completed"
        assert rec["source"] == "artifact_file"
        assert not expected_artifact.exists()

        updated = store.get_backlog_item(item["id"], db_path=db_file)
        assert updated is not None
        assert updated["status"] == "refining"
        assert updated["project"] == "personal-assistant"
        assert updated["title"] == "修復夜間草擬結案解析：實體 JSON 產物檔優先"
        assert "## 驗收標準 (DoD)" in updated["context"]


def test_nightly_draft_reverse_search_turns_when_artifact_missing(tmp_path: Path):
    db_file = tmp_path / "backlog.db"
    item = store.add_backlog_item(
        title="補強多回合草擬回溯解析",
        project="personal-assistant",
        context="初始脈絡",
        db_path=db_file,
    )
    missing_artifact = tmp_path / "draft_outputs" / f"{item['id']}.json"
    night_now = datetime(2026, 12, 7, 3, 0, tzinfo=timezone(timedelta(hours=8)))
    store.update_auto_dispatch_config(
        {
            "active_draft_mode": "track_a",
            "active_draft_item_id": item["id"],
            "active_draft_agent": "draft-reverse-agent",
            "active_draft_output_path": str(missing_artifact),
        },
        db_path=db_file,
    )

    historical_json_turn = (
        "以下為完整規格：\n```json\n"
        + json.dumps(
            {
                "proposals": [
                    {
                        "item_id": item["id"],
                        "project": "personal-assistant",
                        "title": "補強多回合草擬回溯解析（歷史回合恢復）",
                        "context": VALID_FOUR_SECTION_SPEC,
                    }
                ]
            },
            ensure_ascii=False,
        )
        + "\n```"
    )
    final_ack_turn = "任務已全部完成，無需修改任何程式碼。"

    with patch.object(disp.settings, "DATA_DIR", tmp_path), patch.object(disp.settings, "BASE_DIR", tmp_path):
        (tmp_path / "herdr_history.json").write_text(
            json.dumps(
                [
                    {
                        "agent": "draft-reverse-agent",
                        "status": "archived",
                        "summary": final_ack_turn,
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with patch(
            "scripts.herdr_coordinator.read_session_turns",
            return_value={
                "assistant_outputs": [
                    "正在唯讀盤點相關模組...",
                    historical_json_turn,
                    final_ack_turn,
                ],
                "latest_reply": final_ack_turn,
            },
        ):
            rec = disp.reconcile_active_auto_dispatch(
                db_path=db_file,
                live_agents=[],
                now=night_now,
            )

    assert rec["state"] == "draft_completed"
    assert rec["source"] == "session_turns_reverse"
    updated = store.get_backlog_item(item["id"], db_path=db_file)
    assert updated is not None
    assert updated["status"] == "refining"
    assert updated["title"] == "補強多回合草擬回溯解析（歷史回合恢復）"
    assert updated["context"] == VALID_FOUR_SECTION_SPEC


def test_nightly_draft_preserves_existing_context_on_invalid_or_incomplete_spec(tmp_path: Path):
    db_file = tmp_path / "backlog.db"
    original_context = "原始重要討論脈絡，絕對不可被結案確認語覆寫"
    item = store.add_backlog_item(
        title="防止純文字覆寫既有規格",
        project="personal-assistant",
        context=original_context,
        db_path=db_file,
    )
    bad_artifact = tmp_path / "draft_outputs" / f"{item['id']}.json"
    bad_artifact.parent.mkdir(parents=True, exist_ok=True)
    bad_artifact.write_text(
        json.dumps(
            {
                "proposals": [
                    {
                        "item_id": item["id"],
                        "project": "personal-assistant",
                        "title": "不完整規格標題",
                        "context": "## 目標\n只有目標\n\n## 已定案決策\n1. 決策\n\n## 排除範圍\n- 排除",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    night_now = datetime(2026, 12, 7, 4, 0, tzinfo=timezone(timedelta(hours=8)))
    store.update_auto_dispatch_config(
        {
            "active_draft_mode": "track_a",
            "active_draft_item_id": item["id"],
            "active_draft_agent": "draft-broken-agent",
            "active_draft_output_path": str(bad_artifact),
        },
        db_path=db_file,
    )

    notices = []
    with patch.object(disp.settings, "DATA_DIR", tmp_path), patch.object(disp.settings, "BASE_DIR", tmp_path), patch.object(
        disp, "_send_telegram_notice", side_effect=lambda msg: notices.append(msg) or True
    ):
        (tmp_path / "herdr_history.json").write_text(
            json.dumps(
                [
                    {
                        "agent": "draft-broken-agent",
                        "status": "archived",
                        "summary": "已結案完成。",
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with patch(
            "scripts.herdr_coordinator.read_session_turns",
            return_value={"assistant_outputs": ["已結案完成。"], "latest_reply": "已結案完成。"},
        ):
            rec = disp.reconcile_active_auto_dispatch(
                db_path=db_file,
                live_agents=[],
                now=night_now,
            )

    assert rec["state"] == "draft_parse_failed"
    assert "missing_section:驗收標準" in rec["reason"]
    assert not bad_artifact.exists()
    assert len(notices) == 1
    assert "防覆寫保護" in notices[0]

    preserved = store.get_backlog_item(item["id"], db_path=db_file)
    assert preserved is not None
    assert preserved["status"] == "pending"
    assert preserved["title"] == "防止純文字覆寫既有規格"
    assert preserved["context"] == original_context


def test_spawn_nightly_draft_agent_uses_plain_chinese_labels_and_truncation(tmp_path: Path):
    long_title = "優化夜間自動草擬督工卡片標題顯示與長度截斷保護機制測試標題"
    calls = []

    def fake_spawn_and_dispatch(**kwargs):
        calls.append(kwargs)
        return {"success": True, "agent": kwargs["name"]}

    with patch("scripts.herdr_coordinator.spawn_and_dispatch", side_effect=fake_spawn_and_dispatch):
        disp._spawn_nightly_draft_agent(
            "track_a",
            "prompt-a",
            tmp_path,
            item_id="35364abcdef",
            item_title=f"  {long_title}  ",
        )
        disp._spawn_nightly_draft_agent("track_a", "prompt-a-legacy", tmp_path, item_id="abc12345")
        disp._spawn_nightly_draft_agent("track_b", "prompt-b", tmp_path)
        disp._spawn_nightly_draft_agent("track_c", "prompt-c", tmp_path)

    assert len(calls) == 4

    c_a = calls[0]
    assert c_a["label"] == "draft-35364a"
    assert c_a["task_title"] == f"夜間規格草擬 · 補齊提案：{long_title[:28]}"
    assert c_a["name"] == f"夜間草擬 · 補齊提案：{long_title[:18]}"
    assert "track_" not in c_a["task_title"]
    assert "track_" not in c_a["name"]

    c_a_legacy = calls[1]
    assert c_a_legacy["label"] == "draft-abc123"
    assert c_a_legacy["task_title"] == "夜間規格草擬 · 補齊提案：未命名提案"
    assert c_a_legacy["name"] == "夜間草擬 · 補齊提案：未命名提案"

    c_b = calls[2]
    assert c_b["label"] == "draft-track-b"
    assert c_b["task_title"] == "夜間規格草擬 · 系統內省巡檢"
    assert c_b["name"] == "夜間草擬 · 系統內省巡檢"
    assert "track_" not in c_b["task_title"]
    assert "track_" not in c_b["name"]

    c_c = calls[3]
    assert c_c["label"] == "draft-track-c"
    assert c_c["task_title"] == "夜間規格草擬 · 外部標竿調研"
    assert c_c["name"] == "夜間草擬 · 外部標竿調研"
    assert "track_" not in c_c["task_title"]
    assert "track_" not in c_c["name"]


def test_run_nightly_draft_cycle_passes_item_title_and_plain_labels_across_tracks(tmp_path: Path):
    db_file = tmp_path / "backlog.db"
    long_title = "建立跨專案自動巡檢與夜間草擬標題白話化機制"
    item = store.add_backlog_item(
        title=long_title,
        project="general",
        context="待補齊脈絡",
        db_path=db_file,
    )
    night_now = datetime(2026, 12, 7, 2, 0, tzinfo=timezone(timedelta(hours=8)))
    store.update_auto_dispatch_config(
        {
            "enabled": True,
            "nightly_draft_enabled": True,
            "nightly_track_cursor": 0,
            "last_user_chat_at": (night_now - timedelta(minutes=60)).isoformat(),
        },
        db_path=db_file,
    )

    spawn_calls = []

    def fake_spawn_and_dispatch(**kwargs):
        spawn_calls.append(kwargs)
        return {"success": True, "agent": kwargs["name"]}

    with patch.object(disp.settings, "DATA_DIR", tmp_path), patch.object(
        disp.settings, "BASE_DIR", tmp_path
    ), patch("scripts.herdr_coordinator.spawn_and_dispatch", side_effect=fake_spawn_and_dispatch):
        res_a = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now,
            quota_service=FakeQuota(90.0, 90.0),
            live_agents=[],
        )
        assert res_a["triggered"] is True
        assert res_a["track"] == "track_a"

        # Clear active draft & pending item so next cycles hit track_b and track_c
        store.update_backlog_item(item["id"], status="refining", db_path=db_file)
        store.update_auto_dispatch_config(
            {
                "active_draft_mode": "",
                "active_draft_item_id": "",
                "active_draft_agent": "",
                "active_draft_output_path": "",
                "last_draft_finish_at": (night_now - timedelta(minutes=60)).isoformat(),
            },
            db_path=db_file,
        )
        res_b = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now + timedelta(minutes=30),
            quota_service=FakeQuota(90.0, 90.0),
            live_agents=[],
        )
        assert res_b["triggered"] is True
        assert res_b["track"] == "track_b"

        store.update_auto_dispatch_config(
            {
                "active_draft_mode": "",
                "active_draft_item_id": "",
                "active_draft_agent": "",
                "active_draft_output_path": "",
                "last_draft_finish_at": (night_now - timedelta(minutes=60)).isoformat(),
            },
            db_path=db_file,
        )
        res_c = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            now=night_now + timedelta(minutes=60),
            quota_service=FakeQuota(90.0, 90.0),
            live_agents=[],
        )
        assert res_c["triggered"] is True
        assert res_c["track"] == "track_c"

    assert len(spawn_calls) == 3
    assert spawn_calls[0]["label"] == f"draft-{item['id'][:6]}"
    assert spawn_calls[0]["task_title"] == f"夜間規格草擬 · 補齊提案：{long_title[:28]}"
    assert spawn_calls[0]["name"] == f"夜間草擬 · 補齊提案：{long_title[:18]}"

    assert spawn_calls[1]["label"] == "draft-track-b"
    assert spawn_calls[1]["task_title"] == "夜間規格草擬 · 系統內省巡檢"
    assert spawn_calls[1]["name"] == "夜間草擬 · 系統內省巡檢"

    assert spawn_calls[2]["label"] == "draft-track-c"
    assert spawn_calls[2]["task_title"] == "夜間規格草擬 · 外部標竿調研"
    assert spawn_calls[2]["name"] == "夜間草擬 · 外部標竿調研"

    for call in spawn_calls:
        assert "track_" not in call["task_title"]
        assert "track_" not in call["name"]


def test_auto_dispatch_keeps_ready_while_running_and_completes_on_success(tmp_path: Path):
    db_file = tmp_path / "dispatch_lifecycle.db"
    item = store.add_backlog_item(
        title="驗證派工期間維持 ready 完工直轉 completed",
        project="personal-assistant",
        context=VALID_FOUR_SECTION_SPEC,
        db_path=db_file,
    )
    store.update_backlog_item(item["id"], status="ready", db_path=db_file)
    store.update_auto_dispatch_config({"enabled": True, "min_5h_pct": 50.0, "min_7d_pct": 50.0}, db_path=db_file)

    with patch.object(disp.settings, "DATA_DIR", tmp_path):
        res_trig = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            quota_service=FakeQuota(90.0, 90.0),
            dispatcher_fn=lambda it, cwd: {"success": True, "agent": "worker-ready-check"},
            live_agents=[],
        )
        assert res_trig["triggered"] is True
        during = store.get_backlog_item(item["id"], db_path=db_file)
        assert during is not None
        assert during["status"] == "ready"
        assert during["dispatch_task_id"] == "worker-ready-check"
        assert store.count_backlog_by_stage(db_path=db_file)["ready"] == 1
        assert store.count_backlog_by_stage(db_path=db_file)["closed"] == 0

        (tmp_path / "herdr_history.json").write_text(
            json.dumps([{"agent": "worker-ready-check", "status": "archived", "question": "✅ 驗收通過"}], ensure_ascii=False),
            encoding="utf-8",
        )
        res_done = disp.run_auto_dispatch_cycle(
            db_path=db_file,
            quota_service=FakeQuota(90.0, 90.0),
            dispatcher_fn=lambda it, cwd: {"success": True, "agent": "unused"},
            live_agents=[],
        )
        assert res_done["reconciled"]["state"] == "completed"
        after = store.get_backlog_item(item["id"], db_path=db_file)
        assert after is not None
        assert after["status"] == "completed"
        assert after["dispatch_task_id"] == ""
        assert store.count_backlog_by_stage(db_path=db_file)["ready"] == 0
        assert store.count_backlog_by_stage(db_path=db_file)["closed"] == 1


def test_auto_dispatch_engine_model_and_gateway_quota(tmp_path):
    db_file = tmp_path / "backlog.db"
    cfg = store.update_auto_dispatch_config(
        {"enabled": True, "engine": "OMP", "model": "Gemini-GW-LB/gemini-4-hydrogen", "min_5h_pct": 50.0, "min_7d_pct": 35.0},
        db_path=db_file,
    )
    assert cfg["engine"] == "omp"
    assert cfg["model"] == "Gemini-GW-LB/gemini-4-hydrogen"

    # Invalid engine falls back to default ("")
    cfg_invalid = store.update_auto_dispatch_config({"engine": "unknown_engine"}, db_path=db_file)
    assert cfg_invalid["engine"] == ""

    class GatewayAwareQuota:
        def get_quota_summary(self, force_refresh=False):
            return {
                "gemini": {"rolling_5h": {"remaining_pct": 95.0}, "weekly_7d": {"remaining_pct": 12.0}},
                "third_party": {"rolling_5h": {"remaining_pct": 88.0}, "weekly_7d": {"remaining_pct": 77.0}},
                "gateways": [
                    {
                        "id": "Gemini-GW-LB",
                        "online": True,
                        "has_usage": True,
                        "rolling_5h_remaining_pct": 70.0,
                        "weekly_remaining_pct": 41.0,
                    }
                ],
            }

    qs = GatewayAwareQuota()
    r5h, r7d, src = disp.resolve_quota_for_target(qs, "omp", "Gemini-GW-LB/gemini-4-hydrogen")
    assert (r5h, r7d, src) == (70.0, 41.0, "gateway:Gemini-GW-LB")

    r5h_c, r7d_c, src_c = disp.resolve_quota_for_target(qs, "agy", "claude")
    assert (r5h_c, r7d_c, src_c) == (88.0, 77.0, "agy:third_party")

    r5h_g, r7d_g, src_g = disp.resolve_quota_for_target(qs, "agy", "hydrogen")
    assert (r5h_g, r7d_g, src_g) == (95.0, 12.0, "agy:gemini")

    r5h_nv, r7d_nv, src_nv = disp.resolve_quota_for_target(qs, "omp", "nvidia/z-ai/glm-5.3-flash")
    assert (r5h_nv, r7d_nv, src_nv) == (100.0, 100.0, "omp:nvidia")

    # Follow main brain prefs when engine/model are empty
    (tmp_path / "brain_prefs.json").write_text(
        json.dumps({"active_engine": "agy", "active_models": {"agy": "claude", "omp": "Gemini-GW-LB/gemini-4-neon"}}),
        encoding="utf-8",
    )
    with patch.object(disp.settings, "DATA_DIR", tmp_path):
        eff_eng, eff_mod = disp.resolve_target_engine_and_model({"engine": "", "model": ""})
        assert (eff_eng, eff_mod) == ("agy", "claude")

