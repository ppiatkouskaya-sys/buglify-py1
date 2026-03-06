from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from database import engine, Base
from routers import auth, users, chat, advertisements


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create tables if they don't exist yet (dev convenience — use Alembic for prod)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(
    title="Buglify API",
    description="Bug reporting and tracking service",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(chat.router)
app.include_router(advertisements.router)


@app.get("/health")
def health_check():
    """Basic liveness probe."""
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/trial")
def trial_endpoint():
    """
    Trial endpoint — reachable from the Internet via ngrok.
    Returns a simple payload to confirm the tunnel is working.
    """
    return JSONResponse(
        content={
            "message": "Hello from Buglify! 🎉 Your ngrok tunnel is working.",
            "service": "buglify-py",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    )


@app.post("/trial/echo")
def trial_echo(body: dict):
    """Echoes back whatever JSON body you POST."""
    return {"echo": body, "timestamp": datetime.now(timezone.utc).isoformat()}
