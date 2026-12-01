from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import console
import voice

app = FastAPI(title="Vonage Call Center Demo")
app.include_router(voice.router)
app.include_router(console.router)


@app.get("/api/health")
async def health():
    return {"status": "ok"}


# The built web app (npm run build in ../web), served from the same origin as the API
_dist = Path(__file__).parent.parent / "web" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
