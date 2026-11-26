from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.errors import register_error_handlers
from app.routers import diagnoses, items

app = FastAPI(title="factor-map-api")

# ブラウザから呼べるのは、アプリの画面（本番）と手元の開発サーバーだけにする。
# CORS はブラウザ向けの制限なので、curl やスクリプト（本番テストなど）からの呼び出しには影響しない。
ALLOWED_ORIGINS = [
    "https://factor-map-web.east-10g.workers.dev",  # 本番の画面
    "http://localhost:5173",  # npm run dev
    "http://127.0.0.1:5173",
    "http://localhost:4173",  # npm run preview
    "http://127.0.0.1:4173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Test-Mode"],
)

register_error_handlers(app)
app.include_router(items.router)
app.include_router(diagnoses.router)


@app.get("/")
def health_check():
    return {"status": "ok"}
