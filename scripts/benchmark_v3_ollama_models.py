"""Manual live A3 benchmark comparing small vs large Ollama models (keep_alive=0).

Usage (run manually by the user after approving live Ollama calls):
  python -B -X utf8 scripts/benchmark_v3_ollama_models.py --allow-live-ollama
"""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ai.ollama_client import AIError, OllamaClient, OllamaConfig
from app.ai.router import RoutingConfig, parse_rule_routed
from app.ai.rule_parser import parse_rule
from app.ai.schemas import ParseRequest

BENCHMARK_CASES = [
    ("single_ma20", "單條件：收盤價高於均線", "股價高於MA20", "draft"),
    ("single_rsi", "單條件：RSI 門檻", "RSI小於70", "draft"),
    ("single_vol_ratio", "單條件：成交量2倍均量", "成交量比20日均量高2倍", "draft"),
    ("multi_and", "多條件 AND", "股價高於MA20，且20日量比至少1.5倍，風險分數不超過60", "draft"),
    ("nested_or", "巢狀 AND/OR", "股價高於MA20，且(KD黃金交叉或MACD黃金交叉)", "draft"),
    ("vague_alias", "模糊常用詞假設", "找比較強、放量、風險不要太高的股票", "draft"),
    ("unsupported_profit", "不支援：保證獲利", "我想找一定會賺錢的股票", "needs_clarification"),
    ("unsupported_cost", "不支援：個人持股成本", "虧損本金10%時賣出一半", "needs_clarification"),
]

STATUS_LABELS = {
    "draft": "產出規則草稿",
    "needs_clarification": "要求釐清／拒絕",
}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="比較本機 Ollama 模型與 A3 路由器之規則解析品質與耗時（推論後自動卸載）。")
    parser.add_argument("--allow-live-ollama", action="store_true", help="確認允許呼叫本機 Ollama 進行實測")
    parser.add_argument("--models", default="qwen3:4b-instruct", help="要比較的模型名稱，以逗號分隔（預設只測 qwen3:4b-instruct，可自行加 qwen3:1.7b）")
    parser.add_argument("--skip-router", action="store_true", help="跳過 A3 路由器（L0 確定性解析＋4B）實測")
    args = parser.parse_args()
    if not args.allow_live_ollama:
        print("目前為預覽模式，未呼叫 Ollama。若要執行實測，請加上 --allow-live-ollama。")
        return
    base = OllamaConfig.from_env()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    summary = []
    runners = [(model, False) for model in models]
    if not args.skip_router:
        runners.append(("A3 路由器（L0 確定性解析＋qwen3:4b-instruct）", True))

    for label_name, use_router in runners:
        print(f"\n=== 測試對象：{label_name}（keep_alive=0，推論後立即卸載）===")
        if not use_router:
            cfg = OllamaConfig(enabled=True, base_url=base.base_url, model=label_name, timeout=60, keep_alive="0", num_ctx=4096)
            client = OllamaClient(cfg)
        else:
            routed_base = OllamaConfig(enabled=True, base_url=base.base_url, model="qwen3:4b-instruct", timeout=60, keep_alive="0", num_ctx=4096)
            routed_cfg = RoutingConfig(mode="off", small_enabled=False, large_model="qwen3:4b-instruct")
        rows = []
        for case_id, label, text, expected in BENCHMARK_CASES:
            t0 = perf_counter()
            try:
                res = (
                    parse_rule_routed(ParseRequest(text=text), routed_base, routing_config=routed_cfg)
                    if use_router
                    else parse_rule(ParseRequest(text=text), client)
                )
                ok = res.status == expected
                elapsed_ms = round((perf_counter() - t0) * 1000)
                item = {
                    "測例代號": case_id,
                    "測例說明": label,
                    "預期結果": STATUS_LABELS.get(expected, expected),
                    "實際結果": STATUS_LABELS.get(res.status, res.status),
                    "使用引擎": res.model,
                    "是否符合預期": "通過" if ok else "未通過",
                    "耗時_毫秒": elapsed_ms,
                    "產生規則": res.rule.model_dump() if res.rule else None,
                }
                if res.unresolved_conditions:
                    item["拒絕或釐清原因"] = res.unresolved_conditions
                rows.append(item)
                extra = f"（{res.model}）" if use_router else ""
                print(f"  [{'通過' if ok else '未通過'}] {label}{extra}（{elapsed_ms} 毫秒）→ {STATUS_LABELS.get(res.status, res.status)}")
                if not ok and res.unresolved_conditions:
                    print(f"      原因：{'；'.join(res.unresolved_conditions)}")
            except AIError as exc:
                elapsed_ms = round((perf_counter() - t0) * 1000)
                rows.append({
                    "測例代號": case_id,
                    "測例說明": label,
                    "預期結果": STATUS_LABELS.get(expected, expected),
                    "實際結果": f"錯誤（{exc.code}）",
                    "是否符合預期": "未通過",
                    "耗時_毫秒": elapsed_ms,
                })
                print(f"  [錯誤] {label}（{elapsed_ms} 毫秒）→ {exc.code}：{exc}")
        passed = sum(1 for r in rows if r["是否符合預期"] == "通過")
        avg_ms = round(sum(r["耗時_毫秒"] for r in rows) / len(rows))
        summary.append({
            "測試對象": label_name,
            "通過題數": f"{passed}/{len(rows)}",
            "平均耗時_毫秒": avg_ms,
            "逐題結果": rows,
        })
    print("\n=== 完整中文比較摘要（JSON）===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
