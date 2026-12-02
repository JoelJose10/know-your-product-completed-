"""
Know Your Product - FastAPI Backend
Main application entry point
"""
import asyncio
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

from app.api import upload, summary, chat, search
from app.services.tracing import configure_langsmith

# Load environment variables
load_dotenv()

# Configure LangSmith tracing
configure_langsmith()

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler for startup/shutdown events"""
    # Startup: Initialize services
    from app.services.qdrant_client import init_qdrant
    await init_qdrant()
    print("✅ Qdrant client initialized")
    
    yield
    
    # Shutdown: Cleanup
    print("👋 Shutting down...")

app = FastAPI(
    title="Know Your Product API",
    description="AI-powered product documentation analysis and chat",
    version="1.0.0",
    lifespan=lifespan
)

# Configure CORS from ALLOWED_ORIGINS (comma-separated). Defaults keep local Vite working.
# Also allow Render static sites (*.onrender.com) so Blueprint deploys work before ALLOWED_ORIGINS is updated.
_default_origins = "http://localhost:5173,http://127.0.0.1:5173"
_allowed_origins = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", _default_origins).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_origin_regex=r"https://.*\.onrender\.com",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(upload.router, tags=["Upload"])
app.include_router(summary.router, tags=["Summary"])
app.include_router(chat.router, tags=["Chat"])
app.include_router(search.router, tags=["Search"])

@app.get("/")
async def root():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "service": "Know Your Product API",
        "version": "1.0.0"
    }

@app.get("/health")
async def health_check():
    """Detailed health check. Answers 503 when the vector store is unreachable."""
    from app.services.tracing import get_tracing_status
    from app.services.qdrant_client import is_reachable

    # The probe is a blocking network call, so keep it off the event loop.
    qdrant_ok = await asyncio.to_thread(is_reachable)

    payload = {
        "status": "healthy" if qdrant_ok else "degraded",
        "qdrant": "connected" if qdrant_ok else "unreachable",
        "llm": (
            "openrouter"
            if os.getenv("OPENROUTER_API_KEY")
            else (
                "openai"
                if os.getenv("OPENAI_API_KEY") or os.getenv("LITE_LLM_KEY")
                else "not configured"
            )
        ),
        "langsmith": get_tracing_status(),
    }
    return JSONResponse(content=payload, status_code=200 if qdrant_ok else 503)
