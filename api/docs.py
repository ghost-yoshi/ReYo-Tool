from _app import app as fastapi_app

async def app(scope, receive, send):
    if scope.get("type") == "http":
        scope = {**scope, "path": "/docs", "raw_path": b"/docs"}
    await fastapi_app(scope, receive, send)
