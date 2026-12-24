from typing import Annotated

from cryptography.fernet import Fernet
from fastapi import Header, HTTPException, status

from app.core.config import get_settings


def _get_fernet() -> Fernet:
    return Fernet(get_settings().encryption_key.encode("utf-8"))


def encrypt_secret(plaintext: str) -> str:
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")


def mask_secret(plaintext: str) -> str:
    if len(plaintext) <= 8:
        return "****"
    return f"{plaintext[:4]}****{plaintext[-4:]}"


async def require_api_key(
    x_aem_api_key: Annotated[str, Header(alias="X-AEM-API-Key")],
) -> str:
    if x_aem_api_key != get_settings().api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid X-AEM-API-Key",
        )
    return x_aem_api_key
