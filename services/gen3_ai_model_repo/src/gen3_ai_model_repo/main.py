"""Gen3 AI Model Repo service application setup."""

from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from gen3pyutils.observability.constants import UNKNOWN_LABEL_VALUE
from starlette.responses import PlainTextResponse

from common.auth import get_user_id
from common.logging_setup import configure_logging
from common.metrics import add_request_metrics_middleware, get_metrics_client
from common.profiling import configure_profiling
from common.telemetry import configure_tracing
from gen3_ai_model_repo import config
from gen3_ai_model_repo.config import logging
from gen3_ai_model_repo.database.db import DataAccessLayer, close_db, get_db_pool
from gen3_ai_model_repo.database.repo_metadata import get_repository_metrics
from gen3_ai_model_repo.metrics import AiModelRepoServiceMetrics
from gen3_ai_model_repo.routes.router import route_aggregator
from gen3_ai_model_repo.storage.helpers import get_storage_provider

API_REQUESTS_COUNTER = "gen3_ai_model_repo_api_requests"
API_REQUESTS_COUNTER_DESCRIPTION = "API requests for Gen3 AI Model Repo."


class UploadBodyTooLargeError(Exception):
    """Raised by the upload receive wrapper when the wire body exceeds its limit."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
        Application lifespan context manager.

        Handles startup and shutdown of the application.

    Args:
        app (FastAPI): Application whose startup and shutdown resources are managed.
    """
    logging.info("Starting up Gen3 AI Model Repository Service")

    await check_db_connection()
    await initialize_storage()
    await update_metrics(app)

    try:
        yield
    finally:
        await close_db()


async def check_db_connection():
    """
    Simple check to ensure we can talk to the database.
    """

    try:
        logging.info("Startup database connection test initiating.")

        await DataAccessLayer(await get_db_pool()).check_connection()
        logging.info("Startup database connection test PASSED.")

    except Exception as exc:
        logging.exception("Startup database connection test FAILED.")
        logging.info(exc)
        raise


async def initialize_storage():
    """Initialize storage provider and ensure backing bucket/path exists."""
    try:
        provider = get_storage_provider()
        await provider.ensure_container()
        logging.info("Storage provider initialized and ready")
    except Exception:
        logging.exception("Startup storage initialization FAILED.")
        raise


def get_app() -> FastAPI:
    """
    Return configured FastAPI app.

    Returns:
        FastAPI: A fully configured FastAPI application instance.
    """

    app = FastAPI(
        title="Gen3 AI Model Repository Service",
        version=version("gen3_ai_model_repo"),
        debug=config.DEBUG,
        root_path=config.URL_PREFIX,
        lifespan=lifespan,
    )
    configure_logging()
    configure_profiling(config.DEPLOYMENT_SERVICE_NAME)
    configure_tracing(app, config.DEPLOYMENT_SERVICE_NAME)
    app.state.metrics = get_metrics_client(app)
    app.state.service_metrics = AiModelRepoServiceMetrics(metrics_client=app.state.metrics)

    @app.middleware("http")
    async def middleware_limit_multipart_upload(request: Request, call_next):
        """
                Reject oversized multipart uploads before FastAPI parses form fields.

                Args:
            request (Request): Incoming request whose commit body is size-limited.
            call_next (Any): Callable that invokes the next middleware or route handler.

        Returns:
                    The downstream response, or HTTP 413 for an oversized request.
        """
        is_commit = request.method == "POST" and "/commit/" in request.url.path
        if not is_commit:
            return await call_next(request)

        # Multipart framing and field headers are bounded overhead; content
        # validation remains enforced by the endpoint after parsing.
        # Commit records are NDJSON and regular-file contents are base64.  The
        # generous framing allowance is still bounded and covers that encoding
        # overhead without making the receive wrapper an unbounded buffer.
        wire_limit = config.COMMIT_MAX_WIRE_BYTES
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > wire_limit:
            return PlainTextResponse("Upload exceeds the maximum allowed size", status_code=413)

        received = 0
        original_receive = request._receive

        async def limited_receive():
            nonlocal received
            message = await original_receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > wire_limit:
                    raise UploadBodyTooLargeError
            return message

        request._receive = limited_receive
        try:
            response = await call_next(request)
        except BaseExceptionGroup as exc:
            # Starlette's BaseHTTPMiddleware wraps receive-side failures in an
            # exception group, so the exception handler above cannot see the
            # original sentinel directly.
            if any(isinstance(error, UploadBodyTooLargeError) for error in exc.exceptions):
                return PlainTextResponse("Upload exceeds the maximum allowed size", status_code=413)
            raise
        if received > wire_limit:
            return PlainTextResponse("Upload exceeds the maximum allowed size", status_code=413)
        return response

    @app.middleware("http")
    async def middleware_refresh_repository_metrics(request: Request, call_next):
        """
        Refresh repository gauges after mutating requests.

        Args:
            request (Request): Incoming HTTP request.
            call_next (Any): Callable that invokes the downstream middleware or handler.

        Returns:
            Response: The downstream response.
        """
        response = await call_next(request)
        if request.method not in {"GET", "HEAD"}:
            try:
                await update_metrics(app)
            except Exception:
                # Metrics refresh must not change the result of a successful API mutation.
                logging.exception("Failed to refresh model repository metrics")
        return response

    @app.exception_handler(UploadBodyTooLargeError)
    async def upload_body_too_large_handler(request: Request, exc: UploadBodyTooLargeError):
        """
        Return a stable 413 response for chunked oversized uploads.

        Args:
            request (Request): Request that exceeded the configured wire-size limit.
            exc (UploadBodyTooLargeError): Size-limit exception raised by the receive wrapper.

        Returns:
            PlainTextResponse: HTTP 413 response for an oversized body.
        """
        del request, exc
        return PlainTextResponse("Upload exceeds the maximum allowed size", status_code=413)

    @app.get("/_status", include_in_schema=False)
    async def status():
        """Return the service liveness status for Kubernetes probes."""
        return {"status": "ok"}

    add_request_metrics_middleware(
        app,
        app.state.metrics,
        counter_name=API_REQUESTS_COUNTER,
        counter_description=API_REQUESTS_COUNTER_DESCRIPTION,
        excluded_paths=config.ENDPOINTS_WITHOUT_METRICS,
        extra_label_names=("user_id",),
        extra_labels=_user_id_label,
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        """
        Convert an unhandled exception into a stable internal-error response.

        Args:
            request (Request): Request that caused the exception.
            exc (Exception): Exception raised while handling the request.

        Returns:
            JSONResponse: HTTP 500 response hiding internal exception details.
        """
        logging.exception(
            "Unhandled exception in model repository API",
            extra={"path": request.url.path, "method": request.method},
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    app.include_router(route_aggregator)

    return app


async def update_metrics(app: FastAPI) -> None:
    """
    Refresh repository gauges from the database after startup or mutations.

    Args:
        app (FastAPI): Application whose repository gauges are refreshed.
    """
    metrics = getattr(app.state, "service_metrics", None)
    if not metrics or not metrics.metrics_client or not metrics.metrics_client.enabled:
        return

    model_count, file_count, total_size_bytes = await get_repository_metrics()
    metrics.add_models_count_metric(model_count)
    metrics.add_stored_files_count_metric(file_count)
    metrics.add_stored_models_size_metric(total_size_bytes)


async def _user_id_label(request: Request) -> dict[str, str]:
    """
    Return the user label used by shared request metrics.

    Returns:
        dict[str, str]: The authenticated user ID or the shared unknown label.
    """
    try:
        return {"user_id": await get_user_id(request=request)}
    except HTTPException as exc:
        logging.debug(f"Could not retrieve user_id. Error: '{exc}'. Setting the unknown metrics label")
        return {"user_id": UNKNOWN_LABEL_VALUE}


app = get_app()
# Keep a stable Uvicorn application target used by deployment and `just run` recipes.
app_instance = app
