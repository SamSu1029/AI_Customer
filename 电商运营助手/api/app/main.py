import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import agent_platform, agent_runs, auth, health, model_settings, products, promotion_links, stores, users, workspace
from app.core.config import API_DIR, get_settings

from app.observability import configure_observability

settings = get_settings()
configure_observability()
app = FastAPI(title=settings.app_name + " — 基础业务与文本模型服务")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
for route in [agent_platform, agent_runs, auth, products, promotion_links, stores, users, workspace, model_settings]:
    app.include_router(route.router, prefix="/api/v1")

uploads_dir = API_DIR / "uploads"
uploads_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")

if __name__ == '__main__':
    print("Hello from api!")
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)

#    uv run uvicorn app.main:app --reload --port 8000
