"""
Know Your Product - FastAPI Backend
Main application entry point
"""
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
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
    
    # Shutdown: release the vectors of the jobs this process holds. Their job records live
    # here, so no other process can serve them, and DEPLOY.md: "Jobs/uploads reset on restart".
    from app.services.job_store import job_store
    from app.services.qdrant_client import delete_job_vectors
    released = 0
    for job in job_store.list_jobs():
        try:
            await delete_job_vectors(job["job_id"])
            released += 1
        except Exception as e:
            print(f"⚠️ Could not release vectors of job {job['job_id']}: {e}")
    if released:
        print(f"🧹 Released vectors of {released} job(s) held by this process")
    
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
    """Detailed health check"""
    from app.services.tracing import get_tracing_status
    
    return {
        "status": "healthy",
        "qdrant": "connected",
        "llm": (
            "openrouter"
            if os.getenv("OPENROUTER_API_KEY")
            else (
                "openai"
                if os.getenv("OPENAI_API_KEY") or os.getenv("LITE_LLM_KEY")
                else "not configured"
            )
        ),
        "langsmith": get_tracing_status()
    }
