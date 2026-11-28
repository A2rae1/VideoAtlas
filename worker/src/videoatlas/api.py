import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from .config import load
from .worker import Worker

worker = Worker(load())


@asynccontextmanager
async def lifespan(app):
    worker.start()
    yield
    worker.stop.set()


app = FastAPI(title="VideoAtlas evidence service", lifespan=lifespan)


class Search(BaseModel):
    owner: str
    course: str
    sources: list[dict] = Field(max_length=100)
    query: str = Field(min_length=1, max_length=1000)


@app.get("/health")
def health():
    return {
        "status": "UP",
        "worker_alive": all(t.is_alive() for t in worker.threads),
        "lanes": {t.name: t.is_alive() for t in worker.threads},
    }


@app.post("/internal/search")
def search(body: Search, x_atlas_internal: str = Header(default="")):
    expected = worker.settings.internal_token.get_secret_value()
    if not expected or not secrets.compare_digest(expected, x_atlas_internal):
        raise HTTPException(401)
    return worker.repo.search(body.owner, body.course, body.sources, body.query)


@app.get("/internal/metrics")
def metrics(authorization: str = Header(default="")):
    expected = worker.settings.metrics_token.get_secret_value()
    if not expected or not secrets.compare_digest(authorization, "Bearer " + expected):
        raise HTTPException(401)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
