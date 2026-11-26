from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import auth, habits
from app.database import get_session

app = FastAPI(title="Трекер привычек")
app.include_router(auth.router)
app.include_router(habits.router)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, error: RequestValidationError):
    # При отсутствии обязательного поля Pydantic включает всё тело запроса в input.
    if request.scope.get("endpoint") in {auth.register, auth.login}:
        return JSONResponse(
            status_code=422, content={"detail": "Проверьте данные для входа"}
        )
    return await request_validation_exception_handler(request, error)


@app.get("/health")
def check_health(session: Annotated[Session, Depends(get_session)]) -> dict[str, str]:
    try:
        session.execute(select(1))
    except SQLAlchemyError as error:
        raise HTTPException(503, "Нет соединения с базой данных") from error
    return {"status": "ok"}
