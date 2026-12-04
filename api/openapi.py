from _app import app as fastapi_app

async def app(scope, receive, send):
    if scope.get("type") == "http":
        scope = {**scope, "path": "/openapi.json", "raw_path": b"/openapi.json"}
    await fastapi_app(scope, receive, send)
