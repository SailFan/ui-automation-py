"""PyCharm / 本地启动入口：直接右键 Run 'run' 即可。"""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "9100")),
        reload=os.environ.get("RELOAD", "false").lower() == "true",
    )
