import asyncio
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware

from .config import PORT, resource_path
from . import config as _cfg
from .auth import cancel_auth, get_pending_login_url, submit_oauth_code, validate_oauth_input
from .client import PixivClient
from .core.database import UpgradeRequired
from .core.upgrade import UpgradeRecoveryRequired
from .core.runtime import Runtime
from .core import diagnostics
from .scheduler import start_scheduler, stop_scheduler
from .security import RequestBoundaryMiddleware
from .networking import access_urls


class _ApiAndAssetGZipMiddleware:
    """Compress JSON API and static assets while skipping binary /images/ responses."""

    def __init__(self, app, minimum_size: int = 1000, compresslevel: int = 5):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path", "").startswith("/images/"):
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)

templates = Jinja2Templates(directory=resource_path("src/templates"))
_server = None
_shutdown_requested = threading.Event()


def get_tracker():
    return getattr(app.state, "runtime", None)


def get_client():
    current = get_tracker()
    return current.client if current else None


def reload_runtime():
    raise RuntimeError("新版目录切换必须使用准备、核验和激活流程")


def create_app(runtime_factory=None, *, authenticate=True, schedule=True, reading_ui=False):
    from .routes.archive_api import create_router
    from .routes.archive_pages import create_pages
    from .core.startup_upgrade import StartupUpgrade
    from .routes.upgrade_api import create_upgrade_router
    from .routes.diagnostic_api import create_diagnostic_router
    from .routes.update_api import create_update_router
    from .updater import AppUpdater

    def default_runtime():
        path = _cfg.DATA_DIR / "pixiv_tracker.db"
        return Runtime(path, _cfg.IMAGES_DIR, create=not path.exists())

    async def connect(interactive=False):
        from .auth import _try_refresh_token, auth
        from .request_policy import AccountChanged, ShutdownRequested
        current = application.state.runtime
        if current is None or application.state.stopping:
            return
        installed_client = None
        try:
            if interactive:
                await asyncio.to_thread(auth)
                connected = True
            else:
                connected = bool(await asyncio.to_thread(_try_refresh_token))
            if connected and not application.state.stopping:
                installed_client = PixivClient()
                current.client = installed_client
                await asyncio.to_thread(current.remote.get_account_id)
                await asyncio.to_thread(current.bookmarks.reconcile_pending)
                if current.client is not installed_client or application.state.runtime is not current:
                    return
                current.bookmarks.request_recent_sync()
                application.state.login_error = None
                if schedule and not application.state.stopping:
                    start_scheduler(current)
        except ShutdownRequested:
            return
        except AccountChanged:
            # A later connection owns the state. This displaced attempt must
            # neither report success nor disconnect the newly installed client.
            return
        except Exception:
            if application.state.runtime is not current:
                return
            if installed_client is not None:
                if not current.disconnect_client(installed_client):
                    return
            elif current.client is not None:
                return
            application.state.login_error = "Pixiv 暂时无法连接，本地图库可继续使用"

    @asynccontextmanager
    async def lifespan(application):
        current = None
        diagnostic_heartbeat = asyncio.create_task(diagnostics.loop_heartbeat()) if diagnostics.enabled() else None
        try:
            with diagnostics.span("runtime.open"):
                current = await asyncio.to_thread(runtime_factory or default_runtime)
            application.state.runtime = current
            # Exit can arrive while the factory is opening the library. Do not
            # start workers or acquire a new page after that remembered intent.
            if _shutdown_requested.is_set() or application.state.stopping:
                application.state.stopping = True
                current.request_stop(cancel_remote=True)
            else:
                with diagnostics.span("runtime.start"):
                    await asyncio.to_thread(current.start)
            if _shutdown_requested.is_set():
                application.state.stopping = True
                current.request_stop(cancel_remote=True)
            if schedule and current.client is not None and not application.state.stopping:
                start_scheduler(current)
            if authenticate and current.client is None and not application.state.stopping:
                application.state.auth_task = asyncio.create_task(connect())
            runtime_db = getattr(current, "database", None)
            if runtime_db is not None and not application.state.stopping:
                updater = AppUpdater(
                    runtime_db,
                    _cfg.DATA_DIR,
                    port_getter=lambda: _cfg.LISTENING_PORT or _cfg.PORT,
                    shutdown_callback=request_shutdown,
                )
                application.state.updater = updater
                updater.start_auto_check()
            application.state.startup_upgrade.ready()
        except UpgradeRecoveryRequired as error:
            application.state.upgrade_required = True
            application.state.startup_upgrade.require_recovery(error)
        except UpgradeRequired:
            application.state.upgrade_required = True
            application.state.startup_upgrade.require()
        except BaseException:
            updater = getattr(application.state, "updater", None)
            if updater is not None:
                updater.stop()
                application.state.updater = None
            if current is not None:
                with diagnostics.span("runtime.failed_start_close"):
                    await asyncio.to_thread(current.close, timeout=None)
            if diagnostic_heartbeat is not None:
                diagnostic_heartbeat.cancel()
                await asyncio.gather(diagnostic_heartbeat, return_exceptions=True)
            application.state.runtime = None
            raise
        try:
            yield
        finally:
            application.state.stopping = True
            upgrade_task = application.state.startup_upgrade.task
            if upgrade_task is not None:
                # A conversion thread must finish its safe boundary and release
                # its lease before this process exits.
                await asyncio.gather(upgrade_task, return_exceptions=True)
            current = application.state.runtime
            updater = getattr(application.state, "updater", None)
            if updater is not None:
                updater.stop()
            application.state.updater = None
            if current is not None:
                current.request_stop(cancel_remote=True)
            if schedule:
                stop_scheduler()
            if authenticate:
                cancel_auth()
                if application.state.auth_task:
                    # Cancelling to_thread only abandons its awaiter, not the
                    # actual thread. Wait until auth cannot install/use runtime.
                    await asyncio.gather(application.state.auth_task, return_exceptions=True)
            if current is not None:
                with diagnostics.span("runtime.close"):
                    await asyncio.to_thread(current.close, timeout=None)
            application.state.runtime = None
            if diagnostic_heartbeat is not None:
                diagnostic_heartbeat.cancel()
                await asyncio.gather(diagnostic_heartbeat, return_exceptions=True)

    @asynccontextmanager
    async def recorded_lifespan(application):
        try:
            async with lifespan(application):
                yield
        except BaseException as exc:
            from src.core import lifecycle
            lifecycle.exception("web_lifespan", exc)
            raise

    release = getattr(sys, "frozen", False)
    application = FastAPI(title="Pixiv Tracking Tool", lifespan=recorded_lifespan,
        docs_url=None if release else "/docs", redoc_url=None if release else "/redoc",
        openapi_url=None if release else "/openapi.json")
    application.state.runtime = None
    application.state.updater = None
    application.state.stopping = False
    application.state.auth_task = None
    application.state.login_error = None
    application.state.upgrade_required = False
    application.state.startup_upgrade = StartupUpgrade(_cfg.DATA_DIR / "pixiv_tracker.db", _cfg.IMAGES_DIR,
        runtime_factory or default_runtime, stopping=lambda:application.state.stopping or _shutdown_requested.is_set())
    application.add_middleware(_ApiAndAssetGZipMiddleware, minimum_size=1000, compresslevel=5)
    application.add_middleware(RequestBoundaryMiddleware)
    application.add_middleware(diagnostics.DiagnosticHTTPMiddleware)
    application.include_router(create_diagnostic_router())
    application.mount("/static", StaticFiles(directory=resource_path("static")), name="static")

    @application.get("/manifest.webmanifest")
    def web_manifest():
        return FileResponse(resource_path("static/manifest.webmanifest"), media_type="application/manifest+json",
                            headers={"Cache-Control": "no-cache"})

    @application.get("/apple-touch-icon.png")
    def apple_touch_icon():
        return FileResponse(resource_path("static/apple-touch-icon.png"), media_type="image/png")

    if reading_ui:
        frontend = Path(resource_path("frontend/dist"))
        if not (frontend / "index.html").is_file():
            raise RuntimeError("阅览前端尚未构建，请先完成 app/frontend 的本地构建")
        application.mount("/reader", StaticFiles(directory=frontend), name="reader")

        @application.get("/")
        @application.get("/flow")
        @application.get("/artists")
        @application.get("/artist/{artist_id}")
        @application.get("/issues")
        @application.get("/settings")
        @application.get("/illust/{work_id}")
        def reader_shell(work_id: int | None = None, artist_id: int | None = None):
            return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})

    def current_runtime():
        return application.state.runtime

    async def upgraded_ready(current):
        if application.state.stopping or _shutdown_requested.is_set():
            raise RuntimeError("程序正在退出")
        application.state.runtime = current
        application.state.upgrade_required = False
        try:
            if schedule and current.client is not None:
                start_scheduler(current)
            if authenticate and current.client is None:
                application.state.auth_task = asyncio.create_task(connect())
        except Exception:
            application.state.runtime = None
            application.state.upgrade_required = True
            raise

    application.include_router(create_upgrade_router(application.state.startup_upgrade,upgraded_ready))

    def switch_root(new_path):
        from . import progress
        from .core.relocation import RelocationBusy, prepare_relocation
        from .data_migration import persist_data_root
        current = current_runtime()
        if current is None:
            return JSONResponse({"ok": False, "error": "图库尚未准备好"}, 503)
        auth_task = application.state.auth_task
        if auth_task is not None and not auth_task.done():
            return JSONResponse({"ok": False, "error": "登录处理中，请完成后再切换目录"}, 409)
        if not progress.begin_maintenance():
            return JSONResponse({"ok": False, "error": "另一个操作正在完成，请稍后再试"}, 409)
        candidate = None
        committed = False
        try:
            current.queue.accept_submissions(False)
            current.bookmarks.accept_submissions(False)
            if schedule:
                stop_scheduler()
            target = Path(new_path).expanduser()
            if not target.is_absolute():
                target = _cfg.PROJECT_ROOT / target
            if target.resolve() == _cfg.DATA_ROOT.resolve():
                return {"ok": True, "message": "数据目录未变化"}
            candidate, report = prepare_relocation(current, _cfg.DATA_ROOT, target)
            candidate.start()
            # All copy/hash/database/startup checks precede the only commit point.
            persist_data_root(_cfg.env_file, target)
            committed = True
            application.state.runtime = candidate
            _cfg.DATA_ROOT = target.resolve()
            _cfg.DATA_DIR, _cfg.IMAGES_DIR = _cfg.DATA_ROOT / "data", _cfg.DATA_ROOT / "images"
            _cfg.DATABASE_URL = f"sqlite:///{_cfg.DATA_DIR / 'pixiv_tracker.db'}"
            os.environ["DATA_ROOT"] = str(_cfg.DATA_ROOT)
            if not current.close():
                # The new instance remains gated; the old lease must stay held
                # until every claimed worker has actually returned.
                raise RuntimeError("原实例尚未完成关闭")
            candidate.queue.accept_submissions(True)
            candidate.bookmarks.accept_submissions(True)
            candidate.bookmarks.reconcile_pending()
            if schedule and candidate.client is not None:
                start_scheduler(candidate)
            return {"ok": True, "message": f"已切换，核对了 {report.image_files} 个图片文件；旧目录保留"}
        except Exception as exc:
            if not committed and candidate is not None:
                candidate.close()
            message = "目录已切换，但后台服务需要重启" if committed else getattr(exc, "user_message", str(exc))
            return JSONResponse({"ok": False, "error": message}, 409 if isinstance(exc, RelocationBusy) else 500)
        finally:
            if not committed:
                current.queue.accept_submissions(True)
                current.bookmarks.accept_submissions(True)
                if schedule and current.client is not None:
                    start_scheduler(current)
            progress.end_maintenance()

    application.include_router(create_router(current_runtime))
    application.include_router(create_update_router(lambda: getattr(application.state, "updater", None)))
    application.include_router(create_pages(current_runtime, templates, _cfg, switch_root=switch_root))

    @application.get("/api/status")
    def status():
        current = current_runtime()
        return {"logged_in": current is not None and current.client is not None,
                "login_url": get_pending_login_url() if authenticate else None,
                "login_error": application.state.login_error,
                "upgrade_required": application.state.upgrade_required,
                "page_size": _cfg.PAGE_SIZE, "pagination_mode": _cfg.PAGINATION_MODE,
                "listening_port": _cfg.LISTENING_PORT, "saved_port": _cfg.PORT}

    @application.post("/api/login")
    async def login():
        if not authenticate:
            return JSONResponse({"ok": False, "error": "隔离验证实例不连接真实账号"}, 503)
        if application.state.auth_task and not application.state.auth_task.done():
            return {"ok": True, "message": "登录正在进行"}
        application.state.auth_task = asyncio.create_task(connect(True))
        return {"ok": True, "message": "已开始登录，本地图库可继续使用"}

    @application.post("/api/submit-code")
    def submit_code(data: dict):
        if not authenticate:
            return JSONResponse({"ok": False, "error": "隔离验证实例不接收账号凭据"}, 503)
        code, error = validate_oauth_input(data.get("code", ""))
        if error:
            return JSONResponse({"ok": False, "error": error}, 422)
        submit_oauth_code(code)
        return {"ok": True}

    @application.exception_handler(ValueError)
    async def invalid_input(request, exc):
        return JSONResponse({"ok": False, "error": "参数无效，请检查后再试"}, 422)

    @application.exception_handler(KeyError)
    async def missing_record(request, exc):
        return JSONResponse({"ok": False, "error": "记录不存在"}, 404)

    return application


app = create_app(reading_ui=Path(resource_path("frontend/dist/index.html")).is_file())


def _print_startup_urls():
    """启动后打印本机可访问链接。"""
    print("\n  Pixiv Tracking Tool 已启动")
    print(f"  本地访问: http://localhost:{PORT}")
    for label, url in access_urls(PORT):
        print(f"  {label}: {url}")

    print()


def main(*, offline=False, ready_callback=None):
    import uvicorn
    import threading
    import socket as _socket

    global _server

    if _shutdown_requested.is_set():
        return

    # 开发版与发布版使用同一双 socket 路径，保证默认行为一致。
    serving_app = create_app(authenticate=False, schedule=False,
                             reading_ui=Path(resource_path("frontend/dist/index.html")).is_file()) if offline else app
    config = uvicorn.Config(serving_app, host=None, port=PORT, loop="src.networking:http_loop_factory",
                            # Cancelling a sync HTTP awaiter does not stop its DB
                            # writer. Drain those requests before closing runtime.
                            log_level="warning", timeout_graceful_shutdown=None, limit_concurrency=128)
    server = uvicorn.Server(config)

    socks = []
    try:
        s_v6 = _socket.socket(_socket.AF_INET6, _socket.SOCK_STREAM)
        s_v6.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        s_v6.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 1)
        s_v6.bind(('::', PORT))
        s_v6.listen(2048)
        socks.append(s_v6)
    except Exception as e:
        print(f"  [warn] IPv6 绑定失败: {e}")

    try:
        s_v4 = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s_v4.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        s_v4.bind(('0.0.0.0', PORT))
        s_v4.listen(2048)
        socks.append(s_v4)
    except Exception as e:
        print(f"  [warn] IPv4 绑定失败: {e}")

    if not socks:
        print("  [ERROR] 无法绑定任何地址，退出")
        return

    _server = server
    startup_done = threading.Event()
    def _after_start():
        while not startup_done.wait(.05) and not _shutdown_requested.is_set():
            if server.started:
                _print_startup_urls()
                if ready_callback is not None:
                    ready_callback()
                return
    threading.Thread(target=_after_start, daemon=True).start()
    if _shutdown_requested.is_set():
        server.should_exit = True
    try:
        server.run(sockets=socks)
        # Uvicorn can log a lifespan exception and return normally. A returned
        # run() is therefore not sufficient evidence of successful cleanup.
        lifespan = getattr(server, "lifespan", None)
        if any(getattr(lifespan, name, False) for name in
               ("startup_failed", "shutdown_failed", "error_occurred")):
            raise RuntimeError("Web service startup or shutdown failed")
    finally:
        startup_done.set()
        _server = None
        for sock in socks:
            try:
                sock.close()
            except OSError:
                pass


def request_shutdown():
    """请求 Web 服务走 Uvicorn lifespan 正常退出。"""
    diagnostics.emit("shutdown.requested", server_exists=_server is not None)
    if not _shutdown_requested.is_set():
        from src.core import lifecycle
        lifecycle.emit("shutdown_requested", source="web_control")
    _shutdown_requested.set()
    cancel_auth()
    if _server is not None:
        _server.should_exit = True
        serving_app = _server.config.app
    else:
        serving_app = app
    state = getattr(serving_app, "state", None)
    if state is not None:
        state.stopping = True
        current = getattr(state, "runtime", None)
        if current is not None:
            current.request_stop(cancel_remote=True)


if __name__ == "__main__":
    main()
