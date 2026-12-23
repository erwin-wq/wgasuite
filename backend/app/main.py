from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1.group_changes import group_changes_router
from app.api.v1.group_delete import group_delete_router
from app.api.v1.license_changes import license_changes_router
from app.api.v1.licensing import licensing_router
from app.api.v1.orgunit_delete import orgunit_delete_router
from app.api.v1.orgunit_occupancy import orgunit_occupancy_router
from app.api.v1.router import api_router
from app.api.v1.user_change_resolution import user_change_resolution_router
from app.api.v1.user_lifecycle import user_lifecycle_router
from app.api.v1.user_security import user_security_router
from app.api.v1.user_security_writes import user_security_writes_router
from app.core.config import get_settings

# Error responses can carry tenant identifiers, correlation IDs or reauthentication state.
# Successful sensitive routes opt into no-store explicitly; every error response gets it here
# because raised HTTPExceptions drop headers set on the route's Response object.
NO_STORE_HEADERS = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        description=(
            "WGASuite is an open-source web platform for Google Workspace administration, "
            "security checks, assessments, and operational workflows."
        ),
        version="0.1.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(RequestValidationError)
    async def request_validation_error_handler(
        _request: object, error: RequestValidationError
    ) -> JSONResponse:
        # Validation inputs can include passwords or other submitted secrets. Keep the
        # useful location/type/message contract while never reflecting raw request values.
        details = []
        for item in error.errors():
            safe_item = {key: value for key, value in item.items() if key != "input"}
            details.append(safe_item)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": jsonable_encoder(details)},
            headers=NO_STORE_HEADERS,
        )

    @app.exception_handler(StarletteHTTPException)
    async def no_store_http_exception_handler(
        request: Request, error: StarletteHTTPException
    ) -> Response:
        response = await http_exception_handler(request, error)
        response.headers.update(NO_STORE_HEADERS)
        return response

    @app.exception_handler(Exception)
    async def no_store_server_error_handler(_request: Request, _error: Exception) -> Response:
        # Same body and status as Starlette's default production 500 response.
        return PlainTextResponse(
            "Internal Server Error",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            headers=NO_STORE_HEADERS,
        )

    @app.get("/health", tags=["system"])
    def health_check() -> dict[str, str]:
        return {"status": "ok", "service": "wgasuite-api"}

    app.include_router(api_router, prefix="/api/v1")
    app.include_router(user_lifecycle_router, prefix="/api/v1")
    app.include_router(user_change_resolution_router, prefix="/api/v1")
    app.include_router(licensing_router, prefix="/api/v1")
    app.include_router(license_changes_router, prefix="/api/v1")
    app.include_router(group_changes_router, prefix="/api/v1")
    app.include_router(group_delete_router, prefix="/api/v1")
    app.include_router(orgunit_occupancy_router, prefix="/api/v1")
    app.include_router(orgunit_delete_router, prefix="/api/v1")
    app.include_router(user_security_router, prefix="/api/v1")
    app.include_router(user_security_writes_router, prefix="/api/v1")
    return app


app = create_app()
