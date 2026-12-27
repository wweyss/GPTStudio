"""Account-owned image and video drafts. No generation or billing calls."""
import base64
import json
import secrets
from sqlalchemy import text
from aiohttp import web


def install(app, platform, bot_token):
    from mini_app import verify_init_data
    from ai_provider import sniff_image_mime

    async def drafts(request):
        def answer(code, **fields):
            return web.json_response(dict(ok=code == 200, **fields), status=code,
                                     headers={"Cache-Control": "no-store"})
        if request.content_type != "application/json" or not 0 < (request.content_length or 0) <= 6000000:
            return answer(400)
        try:
            data = await request.json()
            if not isinstance(data, dict):
                return answer(400)
            if "initData" in data:
                tid = verify_init_data(data.pop("initData"), bot_token)
                uid = await platform.db.telegram_account(tid)
            else:
                uid, token = await platform.session(request)
                if not token or not platform.writes_ok(request, token):
                    return answer(403)
            if uid is None:
                return answer(401)
        except (ValueError, TypeError, AttributeError, RecursionError):
            return answer(401)
        op = data.get("op")
        params = {"uid": uid, "id": str(data.get("id", ""))[:40]}
        async with platform.db.engine.begin() as conn:
            async def sql(statement):
                return await conn.execute(text(statement), params)
            if op == "save":
                d = data.get("draft")
                if not isinstance(d, dict) or set(d) != {"kind","model","prompt","ratio","count","duration","files"}:
                    return answer(400)
                if (d["kind"] not in ("image","video") or not isinstance(d["prompt"],str)
                        or not 0 < len(d["prompt"].strip()) <= 3000 or not isinstance(d["model"],str)
                        or len(d["model"]) > 64 or not isinstance(d["ratio"],str) or len(d["ratio"]) > 10
                        or type(d["count"]) is not int or not 1 <= d["count"] <= 4
                        or type(d["duration"]) is not int or not 0 <= d["duration"] <= 180
                        or not isinstance(d["files"],list) or len(d["files"]) > (1 if d["kind"]=="video" else 4)):
                    return answer(400)
                try:
                    for raw in d["files"]:
                        if not isinstance(raw,str) or not sniff_image_mime(base64.b64decode(raw,validate=True)):
                            return answer(400)
                except ValueError:
                    return answer(400)
                params.update(lockkey=str(uid), id=secrets.token_hex(16), payload=json.dumps(d,ensure_ascii=False))
                await sql("SELECT pg_advisory_xact_lock(hashtext('studio-drafts'), hashtext(:lockkey))")
                if (await sql("SELECT count(*) FROM studio_drafts WHERE owner_id=:uid")).scalar() >= 10:
                    return answer(409)
                await sql("INSERT INTO studio_drafts(owner_id,id,payload) VALUES(:uid,:id,CAST(:payload AS jsonb))")
            elif op == "delete":
                await sql("DELETE FROM studio_drafts WHERE owner_id=:uid AND id=:id")
            elif op == "read":
                row = (await sql("SELECT payload FROM studio_drafts WHERE owner_id=:uid AND id=:id")).scalar()
                return answer(200,draft=row) if row else answer(404)
            elif op != "list":
                return answer(400)
            rows = await sql("SELECT id,left(payload->>'prompt',80) FROM studio_drafts WHERE owner_id=:uid ORDER BY created_at DESC")
            return answer(200,items=[dict(id=i,title=t) for i,t in rows])

    app.router.add_post("/api/studio/drafts", drafts)
