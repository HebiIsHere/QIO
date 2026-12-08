"""本地语义检索模型（ONNX）的运行时状态与热接。

为什么要有这条路由：模型包由桌面壳负责下载（55MB，首次启动后台装）。如果装好
之后只能靠「重启应用」生效，用户就会停在「设置页已就位、检索还是关键词」的状态
里过完这一整场会话。

* `GET  /api/local-model/status` —— 只读：这个后端进程现在用的是 onnx 还是 bm25；
* `POST /api/local-model/reload` —— 幂等：把已经就位的模型热接进当前进程。

安全边界：两个接口都不联网、不下载、不改任何文件；只读本机模型目录并替换
进程内引用。「磁盘上有模型包」是桌面壳的事实，这里回答的是「进程里生效了没有」。
"""

from __future__ import annotations

from typing import Any


def register_local_model_routes(app: Any, ctx: Any) -> None:
    """把本地模型状态/热接路由挂到一个已创建的 FastAPI app 上（只登记一次）。"""

    @app.get("/api/local-model/status")
    async def local_model_status() -> Any:
        return ctx.embedding_status()

    @app.post("/api/local-model/reload")
    async def local_model_reload() -> Any:
        # 同步执行：首次热接要嵌入没有缓存的文档，与启动时的全量索引同一条路径。
        # 放在线程里会变成「工作线程读又写同一条 sqlite 连接」，这是本仓库明确
        # 禁止的写法（见 api/server.py 的 to_thread 教训）。
        return ctx.reload_embedding()
