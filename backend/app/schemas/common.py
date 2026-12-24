from pydantic import BaseModel


class ApiResponse[T](BaseModel):
    code: int = 0
    message: str = "ok"
    data: T | None = None


def ok[T](data: T | None = None, message: str = "ok") -> ApiResponse[T]:
    return ApiResponse(code=0, message=message, data=data)
