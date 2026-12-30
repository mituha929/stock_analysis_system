"""Isolated ASGI, real read-only MySQL + local Ollama, no Capital lifespan."""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import time
from urllib.request import build_opener,ProxyHandler

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


async def post(app,path,body):
    messages=[]
    async def receive(): return dict(type="http.request",body=json.dumps(body).encode("utf-8"),more_body=False)
    async def send(message): messages.append(message)
    await app(dict(type="http",asgi={"version":"3.0"},http_version="1.1",method="POST",scheme="http",
        path=path,raw_path=path.encode(),query_string=b"",headers=[(b"content-type",b"application/json")],
        client=("127.0.0.1",1),server=("entry-test",80),root_path=""),receive,send)
    return messages[0]["status"],json.loads(b"".join(m.get("body",b"") for m in messages[1:]))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--allow-live-read",action="store_true")
    parser.add_argument("--intent",choices=("buy","sell","add","reduce"),default="buy")
    parser.add_argument("--env-file",type=Path,default=ROOT/".env",help="指定 .env 路徑（worktree 沒有 .env 時可傳入主目錄的 ..\\capital_api\\.env）")
    parser.add_argument("--use-previous-day",action="store_true",help="17:30 後若今日日 K 未到齊，明確確認改用前一交易日資料執行")
    args=parser.parse_args()
    if not args.allow_live_read:
        parser.error("請加上 --allow-live-read 以確認執行本機 Ollama 模型與唯讀資料庫實測")
    from dotenv import load_dotenv
    if not args.env_file.is_file():
        parser.error(f"找不到設定檔：{args.env_file}（請用 --env-file 指定主目錄的 ..\\capital_api\\.env）")
    load_dotenv(args.env_file)
    from fastapi import FastAPI
    from app.api.ai_rules import router
    from app.ai.ollama_client import OllamaClient,OllamaConfig
    config=OllamaConfig.from_env()
    if config.keep_alive!="0":
        raise RuntimeError("請先設定 OLLAMA_RULE_KEEP_ALIVE=0，才能驗證模型使用後自動卸載行為")
    if config.base_url not in {"http://127.0.0.1:11434","http://localhost:11434"}:
        raise RuntimeError("本驗收腳本僅允許連線本機 Ollama 服務")
    opener=build_opener(ProxyHandler({}))
    def loaded():
        with opener.open(config.base_url+"/api/ps",timeout=10) as response:
            return [dict(name=m["name"],size=m.get("size"),size_vram=m.get("size_vram"))
                    for m in json.load(response).get("models",[]) if m["name"]==config.model]
    # Controlled warmup makes the allocation/unload measurable. No model pull.
    warm=OllamaClient(replace(config,keep_alive="1m"))
    warm.chat([dict(role="user",content="Return JSON with ok=true.")],
        dict(type="object",properties=dict(ok=dict(type="boolean")),required=["ok"],additionalProperties=False))
    before=loaded()
    app=FastAPI();app.include_router(router)
    async def run():
        actions={"buy":("買進","single_stock_entry"),"sell":("賣出","single_stock_exit"),
                 "add":("加碼","single_stock_add"),"reduce":("減碼","single_stock_reduce")}
        word,intent=actions[args.intent]
        text=f"我想要確認2454是否可以{word}"
        preview_body=dict(text=text)
        if args.use_previous_day:
            preview_body["settings"]=dict(use_previous_trading_day=True)
        status,p=await post(app,"/api/v1/ai/rules/preview",preview_body)
        assert status==200 and p["intent"]==intent and p["preview_id"],p
        status,result=await post(app,"/api/v1/ai/rules/execute",dict(preview_id=p["preview_id"],revision=p["revision"],
            text=p["original_text"],settings=p["settings"],confirmed=True,assumptions_confirmed=True))
        assert status==200 and result["symbol"]=="2454" and result["intent"]==intent,result
        return result
    try:
        result=asyncio.run(run())
        after=loaded()
        for _ in range(10):
            if not after: break
            time.sleep(1);after=loaded()
        report=dict(checked_at=datetime.now(timezone.utc).isoformat(),test_only=True,
            result=result,model_before=before,model_after=after,model_unloaded=not after,
            database_read_only=True,capital_used=False,production_api_restarted=False)
        path=ROOT/"output"/"diagnostics"/("single-stock-entry-"+datetime.now().strftime("%Y%m%d-%H%M%S")+".json")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(report,ensure_ascii=False,default=str,indent=2),encoding="utf-8")
        intent_zh={"single_stock_entry":"買進觀察","single_stock_exit":"賣出／出場觀察",
                   "single_stock_add":"加碼觀察","single_stock_reduce":"減碼觀察"}.get(result["intent"],result["intent"])
        data_zh={"available":"資料可用","stale_data":"資料過期","missing_data":"缺少資料",
                 "insufficient_data":"資料不足","outside_universe":"不在範圍內"}.get(result["data_status"],result["data_status"])
        ai_zh={"explained":"已完成解讀","unavailable":"模型無法使用","not_requested":"未呼叫模型"}.get(result["ai"]["status"],result["ai"]["status"])
        print(json.dumps({
            "報告檔案": str(path),
            "股票代號": result["symbol"],
            "觀察意圖": intent_zh,
            "資料狀態": data_zh,
            "AI解讀狀態": ai_zh,
            "執行前已載入模型": before,
            "執行後仍載入模型": after,
            "模型已卸載": "是" if not after else "否",
            "資料庫唯讀": "是",
            "是否使用群益": "否",
        },ensure_ascii=False,indent=2),flush=True)
        assert result["data_status"]=="available" and result["ai"]["status"]=="explained", "資料或 AI 解讀未通過，請查看診斷報告"
        assert not after,"模型尚未卸載，請查看診斷報告"
    finally:
        # Also release the deliberate warmup after a failed DB/model test.
        from urllib.request import Request
        try:
            request=Request(config.base_url+"/api/generate",data=json.dumps(dict(model=config.model,keep_alive=0)).encode(),
                            headers={"Content-Type":"application/json"},method="POST")
            with opener.open(request,timeout=15) as response: response.read()
        except Exception:
            pass


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
