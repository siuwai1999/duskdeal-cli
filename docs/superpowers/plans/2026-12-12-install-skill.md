# 安裝改善 + 輸出瘦身 + SKILL Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or executing-plans. Steps use checkbox syntax.

**Goal:** 一行安裝（免 pytest/cryptography）、`--version`/`doctor` 健檢、AI 省 token 的輸出旗標、`SKILL.md` 語意教學。
**Architecture:** 三條不重疊寫入線 — (A) packaging/version/doctor/auth 提示，(B) output slimming 三命令旗標，(C) README+SKILL.md 文件（orchestrator 親寫）。
**Tech Stack:** Python >=3.11, argparse, setuptools, pytest。
**Spec:** `docs/superpowers/specs/2026-12-12-install-skill-design.md`

## Global Constraints
- base dependencies 只剩 `requests>=2.32`；extra 名稱固定 `seven-eleven = ["cryptography>=42"]`。
- JSON 一律單一物件 `schema_version:1`；錯誤 stderr + exit code 慣例不變。
- 不變更 `--limit` 預設（nearby None / search 10）。
- 舊程式化呼叫端 Namespace 可能無新旗標：執行期一律 `getattr(args, "compact", False)`。
- lane 驗證只跑自己 focused tests，不跑全套（全套由 orchestrator 收尾跑）。

## Task A: Packaging + --version + doctor + auth 提示
**Files:** Modify `pyproject.toml:10-13`, `cli/main.py`, `adapters/seven_eleven_tw/auth.py`（465-469、702-718 兩處訊息與 import 順序）；Create `cli/doctor.py`, `tests/test_doctor.py`；Modify `tests/test_cli.py`（version 測試）。
**Interfaces:**
- `cli/doctor.py`: `register(subparsers)`, `run(args) -> int`；args: `--live`, `--lat=25.033`, `--lng=121.565`；emit `{"command":"doctor","ok":bool,"checks":[{"name","status","detail"}]}`；status ∈ ok/warn/fail；無 fail → 0 否則 1。
- checks: version, python(>=3.11 fail), requests(fail), cryptography(warn+extra 提示), broker(`auth.get_token_broker_url()`)、credentials(`auth.credential_status()["live_ready"]`)、entry_point(`shutil.which("duskdeal")`，缺 warn)。`--live` 才逐 adapter `nearby(lat,lng,limit=1)`，至少一家成功 ok。
- version: `cli/main.py` `_version()` 用 `importlib.metadata`，fallback `"0.1.0"`；`parser.add_argument("--version", action="version", version=f"duskdeal {_version()}")`。
- [ ] 寫失敗測試（doctor payload / --version 輸出含 duskdeal）
- [ ] 跑 `python3 -m pytest tests/test_doctor.py tests/test_cli.py -q` 確認 fail
- [ ] 實作後重跑通過，回報 exact command + exit status

## Task B: 輸出瘦身 --compact / --no-pictures
**Files:** Create `output/slim.py`, `tests/test_output_slim.py`；Modify `cli/nearby.py:38-57,86-147`, `cli/search.py:41-76,142-166`, `cli/store.py:26-51,98`。
**Interfaces:**
- `output/slim.py`: `slim_payload(payload: dict, *, compact: bool = False, no_pictures: bool = False) -> dict`；no_pictures 遞迴移除 `picture_url`；compact 再移除 `latitude`/`longitude`；未啟用回傳原 payload；啟用時不 mutate 原物件（deep copy 語意）。
- 三命令 register 加 `--compact`、`--no-pictures`（store_true）；run 以 `getattr` 取值並在每次成功 `emit` 前套用（nearby limit==0 空結果可不套用）。
- [ ] 寫失敗測試（picture_url/座標移除、原物件不變、nearby --compact 整合）
- [ ] 跑 `python3 -m pytest tests/test_output_slim.py -q` 確認 fail → 實作 → 通過

## Task C: README + SKILL.md（orchestrator）
- README Quick start 改 uv tool 一行安裝 + pipx 備案、`duskdeal doctor`、`--version`；`[seven-eleven]` extra 說明。
- 根目錄 `SKILL.md`：觸發詞、`total_qty:null` 語意、nearby→store 兩段查法、折扣時段、兩家 updated_at、庫存易變、`--limit 5-10 --compact`。

## 收尾驗證（orchestrator）
- 全套 `pytest -q`；`duskdeal --version`；`duskdeal doctor`（離線）；`uv tool install` 隔離 venv 冒煙（若 uv 可用）；無 tag 時建立本地 `v0.1.0` tag（不 push）。
