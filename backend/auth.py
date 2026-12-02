"""
Módulo de autenticación administrativa para Kipustock (Costo $0).
Protege los endpoints del panel de administración mediante cookies HttpOnly
firmadas con HMAC-SHA256, hash seguro scrypt y límite de intentos de login.
"""

import os
import hmac
import time
import base64
import hashlib
import secrets
from collections import defaultdict
from typing import Optional, Dict, Any

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import ConfiguracionTienda

SESSION_COOKIE_NAME = "kipustock_admin_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 días

# Protección básica contra fuerza bruta en memoria (máx. 10 fallos cada 5 min por IP)
_FAILED_ATTEMPTS: Dict[str, list] = defaultdict(list)
_MAX_FAILED_ATTEMPTS = 10
_RATE_LIMIT_WINDOW_SECONDS = 300


def hash_password(password: str) -> str:
    """Genera un hash seguro con sal aleatoria usando scrypt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password_hash(password: str, stored_hash: str) -> bool:
    """Verifica una contraseña contra un hash scrypt en tiempo constante."""
    try:
        parts = stored_hash.split("$")
        if len(parts) != 3 or parts[0] != "scrypt":
            return False
        salt = base64.b64decode(parts[1])
        expected = base64.b64decode(parts[2])
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def _get_env_admin_password() -> str:
    return os.getenv("ADMIN_PASSWORD", "").strip()


def get_or_create_store_config(db: Session) -> ConfiguracionTienda:
    cfg = db.query(ConfiguracionTienda).first()
    if not cfg:
        cfg = ConfiguracionTienda(
            nombre_tienda="KipuStock Store",
            whatsapp_ventas="51944830586",
            mensaje_bienvenida="¡Bienvenido a KipuStock Store! Productos de alta rotación con entrega inmediata y garantía.",
            instrucciones_pago="Realiza tu pago vía Yape o Plin al número oficial (51944830586) y envía la constancia por WhatsApp para validar y despachar tu pedido de inmediato."
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def is_setup_required(db: Session) -> bool:
    """Retorna True si aún no se ha configurado contraseña por entorno ni en base de datos."""
    if _get_env_admin_password():
        return False
    cfg = db.query(ConfiguracionTienda).first()
    return not (cfg and cfg.admin_password_hash)


def verify_admin_credentials(password: str, db: Session) -> bool:
    """Verifica la contraseña administrativa (entorno o hash en BD)."""
    if not password:
        return False
    env_pass = _get_env_admin_password()
    if env_pass and hmac.compare_digest(password, env_pass):
        return True
    cfg = db.query(ConfiguracionTienda).first()
    if cfg and cfg.admin_password_hash:
        return verify_password_hash(password, cfg.admin_password_hash)
    return False


def _get_signing_key(db: Session) -> bytes:
    """
    Obtiene la clave HMAC para firmar cookies de sesión.
    Al derivarse del hash de contraseña / secreto de entorno, sobrevive reinicios
    en Render y revoca automáticamente sesiones anteriores al cambiar la clave.
    """
    explicit_secret = os.getenv("ADMIN_SESSION_SECRET", "").strip()
    env_pass = _get_env_admin_password()
    cfg = db.query(ConfiguracionTienda).first()
    db_hash = (cfg.admin_password_hash or "") if cfg else ""
    db_url = os.getenv("DATABASE_URL", "kipustock-local")
    seed = f"kipustock-session-v1|{explicit_secret}|{env_pass}|{db_hash}|{db_url}"
    return hashlib.sha256(seed.encode("utf-8")).digest()


def create_session_token(db: Session) -> str:
    """Crea un token de sesión firmado con expiración."""
    exp = int(time.time()) + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(12)
    payload = f"admin:{exp}:{nonce}"
    sig = hmac.new(_get_signing_key(db), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_session_token(token: Optional[str], db: Session) -> bool:
    """Valida firma y expiración del token de sesión."""
    if not token or not isinstance(token, str):
        return False
    try:
        parts = token.split(":")
        if len(parts) != 4 or parts[0] != "admin":
            return False
        exp = int(parts[1])
        if time.time() > exp:
            return False
        payload = f"{parts[0]}:{parts[1]}:{parts[2]}"
        expected_sig = hmac.new(_get_signing_key(db), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(parts[3], expected_sig)
    except Exception:
        return False


def set_admin_session_cookie(response: Response, request: Request, db: Session) -> None:
    token = create_session_token(db)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_admin_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def check_rate_limit(client_ip: str) -> None:
    now = time.time()
    attempts = [ts for ts in _FAILED_ATTEMPTS[client_ip] if now - ts < _RATE_LIMIT_WINDOW_SECONDS]
    _FAILED_ATTEMPTS[client_ip] = attempts
    if len(attempts) >= _MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos. Espera 5 minutos antes de volver a intentarlo.",
        )


def record_failed_attempt(client_ip: str) -> None:
    _FAILED_ATTEMPTS[client_ip].append(time.time())


def clear_failed_attempts(client_ip: str) -> None:
    _FAILED_ATTEMPTS.pop(client_ip, None)


def is_admin_authenticated(request: Request, db: Session) -> bool:
    """Verifica si la petición tiene una sesión administrativa válida."""
    if is_setup_required(db):
        return False

    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token and verify_session_token(cookie_token, db):
        return True

    # Soporte opcional para integraciones/scripts mediante cabecera X-Admin-Password o Bearer
    header_pass = request.headers.get("x-admin-password", "").strip()
    if header_pass and verify_admin_credentials(header_pass, db):
        return True

    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        bearer_val = auth_header[7:].strip()
        if verify_session_token(bearer_val, db) or verify_admin_credentials(bearer_val, db):
            return True

    return False


def require_admin(request: Request, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Dependencia FastAPI que exige sesión de administrador válida."""
    if is_setup_required(db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Configuración inicial de contraseña de administrador requerida.",
            headers={"X-Admin-Setup-Required": "true"},
        )
    if not is_admin_authenticated(request, db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesión de administrador requerida. Inicia sesión para continuar.",
        )
    return {"role": "admin"}
