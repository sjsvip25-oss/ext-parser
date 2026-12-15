"""Run the Phase 1/2 unified API application from the repository root."""
from __future__ import annotations

import os

import uvicorn


if __name__ == "__main__":
    uvicorn.run(
        "app:app",
        host=os.environ.get("ESCRITURA_HOST", "127.0.0.1"),
        port=int(os.environ.get("ESCRITURA_PORT", "8765")),
        reload=False,
    )
