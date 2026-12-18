from fastapi import FastAPI, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.api.v1.user_lifecycle import user_lifecycle_router
from app.core.config import get_settings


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
            headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
        )

    @app.get("/health", tags=["system"])
    def health_check() -> dict[str, str]:
        return {"status": "ok", "service": "wgasuite-api"}

    app.include_router(api_router, prefix="/api/v1")
    app.include_router(user_lifecycle_router, prefix="/api/v1")
    return app


app = create_app()
