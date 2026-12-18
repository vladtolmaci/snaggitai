import os, sys, asyncio, asyncpg
os.environ.update(SUPABASE_URL="http://127.0.0.1:8899", SUPABASE_KEY="KEY", BOT_TOKEN="123:TEST", DATABASE_URL="postgresql://postgres@/snag?host=/tmp&port=5544", MANAGER_IDS="1", ASSETS_DIR=os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,os.path.abspath(os.path.join(os.path.dirname(__file__),"../../..")))
from app_v2 import server as S
SENT=[]
MSGS=[]
class _M:
    def __init__(s,i): s.message_id=i
class FakeBot:
    async def send_document(self, **k): await asyncio.sleep(1.5); SENT.append(k["chat_id"])
    async def send_message(self, **k): MSGS.append(("send",k["chat_id"],k["text"])); return _M(len(MSGS))
    async def edit_message_text(self, **k): MSGS.append(("edit",k["chat_id"],k["text"]))
class FakeTG: bot=FakeBot()
import concurrent.futures
S.app.router.on_startup.clear(); S.app.router.on_shutdown.clear()
@S.app.on_event("startup")
async def st():
    asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(64))
    S.pool = await asyncpg.create_pool(S.DB_URL, min_size=1, max_size=8, init=S.jsonb_codec, statement_cache_size=0)
    S.tg = FakeTG()
    await S.pool.execute("update app.reports set status='queued' where status='running'")
    for _ in range(S.REPORT_WORKERS): asyncio.create_task(S.worker())
@S.app.get("/__stats")
async def stats():
    import bot; return {"msgs":MSGS[-12:],"nmsgs":len(MSGS),"sent":len(SENT), "storage":bot.STATS, "pool_size":S.pool.get_size(), "idle":S.pool.get_idle_size()}
S.app.router.routes.insert(0, S.app.router.routes.pop())
import uvicorn; uvicorn.run(S.app, host="127.0.0.1", port=8811, log_level="warning")
