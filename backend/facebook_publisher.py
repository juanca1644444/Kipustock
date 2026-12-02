"""
Publicador automático para Página de Facebook (Meta Graph API) - KipuStock.
Soporta publicación multi-foto (subiendo archivos locales directamente como multipart
o desde URLs remotas) y verificación de credenciales.
"""

import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
import httpx

from backend.database import UPLOADS_DIR, PRODUCT_IMAGES_DIR

logger = logging.getLogger("kipustock.facebook")

GRAPH_API_VERSION = "v21.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"


def _resolve_local_image_path(url_or_path: str) -> Optional[Path]:
    """Si la foto es un archivo local (/uploads/... o /product_images/...), devuelve su Path."""
    if not url_or_path:
        return None
    clean = url_or_path.strip()
    if clean.startswith("/uploads/"):
        p = UPLOADS_DIR / clean[len("/uploads/"):]
        return p if p.is_file() else None
    if clean.startswith("/product_images/"):
        p = PRODUCT_IMAGES_DIR / clean[len("/product_images/"):]
        return p if p.is_file() else None
    return None


def test_facebook_connection(page_id: str, access_token: str) -> Dict[str, Any]:
    """
    Verifica el token en Meta Graph API y auto-detecta el Page ID real de la página
    (tanto si el usuario pegó un Page Access Token como un User Access Token).
    """
    pid = (page_id or "").strip()
    tok = (access_token or "").strip()
    if not tok:
        return {"ok": False, "error": "Falta el Page Access Token."}

    try:
        with httpx.Client(timeout=15.0) as client:
            # 1. Intentar directamente con el Page ID configurado si existe
            if pid:
                r = client.get(
                    f"{GRAPH_BASE}/{pid}",
                    params={"fields": "id,name,link,category", "access_token": tok},
                )
                data = r.json()
                if r.status_code == 200 and data.get("id"):
                    return {
                        "ok": True,
                        "page_id": str(data.get("id")),
                        "page_name": data.get("name"),
                        "page_link": data.get("link"),
                        "resolved_token": tok,
                        "auto_detected": False,
                    }

            # 2. Auto-detectar vía /me (si ya es un Page Access Token, /me devuelve la Página directamente)
            r_me = client.get(
                f"{GRAPH_BASE}/me",
                params={"fields": "id,name,category,link", "access_token": tok},
            )
            me_data = r_me.json() if r_me.content else {}

            if r_me.status_code == 200 and me_data.get("id") and me_data.get("category"):
                return {
                    "ok": True,
                    "page_id": str(me_data["id"]),
                    "page_name": me_data.get("name"),
                    "page_link": me_data.get("link"),
                    "resolved_token": tok,
                    "auto_detected": True,
                }

            # 3. Si es un User Access Token, buscar sus páginas administradas en /me/accounts
            r_acc = client.get(
                f"{GRAPH_BASE}/me/accounts",
                params={"fields": "id,name,access_token,link,category", "access_token": tok},
            )
            acc_data = r_acc.json() if r_acc.content else {}
            pages = acc_data.get("data") if isinstance(acc_data.get("data"), list) else []
            if pages:
                # Priorizar página cuyo nombre contenga KIPUSTOCK o coincida con pid
                chosen = next(
                    (p for p in pages if "kipustock" in str(p.get("name", "")).lower() or str(p.get("id")) == pid),
                    pages[0],
                )
                return {
                    "ok": True,
                    "page_id": str(chosen["id"]),
                    "page_name": chosen.get("name"),
                    "page_link": chosen.get("link"),
                    "resolved_token": chosen.get("access_token") or tok,
                    "auto_detected": True,
                }

            # Si /me respondió sin category y sin páginas en /me/accounts
            if r_me.status_code == 200 and me_data.get("id"):
                return {
                    "ok": False,
                    "error": (
                        f"El token pertenece a '{me_data.get('name')}' pero no tiene acceso a ninguna Página de Facebook. "
                        "En el Explorador de la API Graph, asegúrate de agregar 'pages_show_list' y 'pages_manage_posts', "
                        "generar el token seleccionando tu página KIPUSTOCK y luego elegir 'KIPUSTOCK' en 'Usuario o página'."
                    ),
                }

            err = me_data.get("error") or acc_data.get("error") or {}
            return {
                "ok": False,
                "error": err.get("message") or f"Error HTTP {r_me.status_code} de Meta Graph API",
                "code": err.get("code"),
            }
    except Exception as e:
        return {"ok": False, "error": f"No se pudo conectar con Facebook: {str(e)}"}


def publish_listing_to_facebook(
    page_id: str,
    access_token: str,
    message: str,
    photo_urls: List[str],
    share_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Publica un anuncio (texto + hasta 10 fotos) en la Página de Facebook usando Meta Graph API.
    Las fotos locales se suben como bytes multipart (funciona incluso desde localhost).
    """
    pid = (page_id or "").strip()
    tok = (access_token or "").strip()
    if not pid or not tok:
        return {
            "ok": False,
            "error": "Configura primero tu Page ID y Page Access Token en Autos & Marketplace.",
        }

    media_ids: List[str] = []
    photo_errors: List[str] = []

    try:
        with httpx.Client(timeout=35.0) as client:
            # 1. Subir hasta 10 fotos como unpublished media (límite estándar de feed multi-foto en Facebook)
            for raw_url in (photo_urls or [])[:10]:
                local_path = _resolve_local_image_path(raw_url)
                if local_path is not None:
                    with open(local_path, "rb") as f:
                        files = {"source": (local_path.name, f, "image/jpeg")}
                        data = {"published": "false", "access_token": tok}
                        resp = client.post(f"{GRAPH_BASE}/{pid}/photos", data=data, files=files)
                elif raw_url.startswith("http://") or raw_url.startswith("https://"):
                    resp = client.post(
                        f"{GRAPH_BASE}/{pid}/photos",
                        data={"url": raw_url, "published": "false", "access_token": tok},
                    )
                else:
                    continue

                try:
                    j = resp.json()
                except Exception:
                    j = {}

                if resp.status_code == 200 and j.get("id"):
                    media_ids.append(str(j["id"]))
                else:
                    err_msg = (j.get("error") or {}).get("message") or f"HTTP {resp.status_code}"
                    photo_errors.append(err_msg)

            # 2. Crear la publicación en el feed de la Página con todas las fotos adjuntas
            feed_payload: Dict[str, Any] = {
                "message": message,
                "access_token": tok,
            }
            if media_ids:
                for idx, mid in enumerate(media_ids):
                    feed_payload[f"attached_media[{idx}]"] = json.dumps({"media_fbid": mid})
            elif share_url and share_url.startswith("https://") and "127.0.0.1" not in share_url and "localhost" not in share_url:
                feed_payload["link"] = share_url

            feed_resp = client.post(f"{GRAPH_BASE}/{pid}/feed", data=feed_payload)
            feed_data = feed_resp.json()

            if feed_resp.status_code == 200 and feed_data.get("id"):
                post_id = str(feed_data["id"])
                post_url = f"https://www.facebook.com/{post_id}"
                return {
                    "ok": True,
                    "post_id": post_id,
                    "post_url": post_url,
                    "photos_uploaded": len(media_ids),
                    "photo_warnings": photo_errors[:3],
                }

            err = feed_data.get("error", {})
            return {
                "ok": False,
                "error": err.get("message") or f"Error HTTP {feed_resp.status_code} al publicar en Facebook",
                "code": err.get("code"),
                "photo_warnings": photo_errors[:3],
            }
    except Exception as e:
        logger.error(f"Error publicando en Facebook: {e}", exc_info=True)
        return {"ok": False, "error": f"Error de red con Meta Graph API: {str(e)}"}
