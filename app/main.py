"""
FastAPI app: /webhook, /simulate, /status, /report, dashboard
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.store import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize database on startup
    init_db()
    yield
    # Cleanup on shutdown if needed


app = FastAPI(lifespan=lifespan)


@app.get("/status")
async def status():
    """Health check endpoint"""
    return {"status": "ok"}


@app.post("/webhook")
async def webhook():
    """GitHub webhook endpoint"""
    return {"status": "accepted"}


@app.post("/simulate")
async def simulate():
    """Simulation endpoint for testing"""
    return {"status": "simulated"}


@app.get("/report")
async def report():
    """Report endpoint for workflow status"""
    return {"status": "report"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
