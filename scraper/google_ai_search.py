"""
Buscador con IA de Google (Gemini + Google Search Grounding) para KipuStock.
Reemplaza el scraping frágil por tiendas con búsqueda web en vivo de Google + análisis comercial IA.
Funciona para cualquier categoría (productos, tecnología, hogar, autos/vehículos, repuestos, etc.)
y mantiene total compatibilidad con el reconocimiento visual de imágenes y el lote de KipuStock.
"""

import os
import re
import json
import time
import logging
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse
from dotenv import load_dotenv
from sqlalchemy.orm import Session

load_dotenv()

logger = logging.getLogger("kipustock.google_ai_search")

MODEL_CASCADE = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
]


def _extract_domain(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host or "Web"
    except Exception:
        return "Web"


def _parse_json_block(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    # Buscar bloque ```json ... ```
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    # Buscar último objeto JSON grande en el texto
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass
    return None


def _check_inventory_match(db: Optional[Session], query: str) -> Optional[Dict[str, Any]]:
    if not db or not query:
        return None
    try:
        from backend.models import ProductoPropio
        tokens = [t.strip().lower() for t in re.split(r"\s+", query) if len(t.strip()) >= 3]
        if not tokens:
            return None
        prods = db.query(ProductoPropio).filter(ProductoPropio.stock > 0).all()
        for p in prods:
            hay = f"{p.nombre or ''} {p.modelo or ''} {p.categoria or ''}".lower()
            hits = sum(1 for tk in tokens if tk in hay)
            if hits >= min(2, len(tokens)):
                return {
                    "id": p.id,
                    "nombre": p.nombre,
                    "stock": p.stock,
                    "precio_venta": p.precio_venta,
                    "sku": p.sku,
                }
    except Exception:
        pass
    return None


def _normalize_image_url(image_filename: Optional[str]) -> str:
    """Normaliza la ruta de imagen subida evitando doble prefijo /uploads//uploads/..."""
    if not image_filename:
        return ""
    s = str(image_filename).strip()
    if s.startswith("http://") or s.startswith("https://") or s.startswith("/uploads/") or s.startswith("/product_images/"):
        return s
    return f"/uploads/{s}"


def _build_item_thumbnail(titulo: str, fallback_thumbs: List[str], idx: int, uploaded_url: str = "") -> str:
    """Garantiza una imagen real para cada tarjeta (miniatura exacta por título o foto subida)."""
    from urllib.parse import quote_plus
    if 0 <= idx < len(fallback_thumbs) and fallback_thumbs[idx]:
        return fallback_thumbs[idx]
    clean_t = re.sub(r"[^a-zA-Z0-9áéíóúÁÉÍÓÚñÑ\s\-]", " ", (titulo or "")).strip()
    words = [w for w in clean_t.split() if len(w) >= 2][:6]
    if words:
        return f"https://tse1.mm.bing.net/th?q={quote_plus(' '.join(words))}&w=360&h=360&c=7&rs=1&p=0"
    if uploaded_url:
        return uploaded_url
    return ""


def _fetch_product_thumbnails(query: str, count: int = 10) -> List[str]:
    """Obtiene miniaturas reales del producto/vehículo vía Bing Images (ligero, sin Playwright)."""
    import httpx
    from urllib.parse import quote_plus

    if not query:
        return []
    url = f"https://www.bing.com/images/async?q={quote_plus(query)}&first=1&count={count}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "es-PE,es;q=0.9",
    }
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            r = client.get(url, headers=headers)
            if r.status_code != 200:
                return []
            raw = re.findall(
                r"https://tse[0-9]+\.mm\.bing\.net/th/id/OIP\.[^\"'\s<>]+|https://tse[0-9]+\.mm\.bing\.net/th\?id=OIP\.[^\"'\s<>]+",
                r.text,
            )
            seen = set()
            clean_urls: List[str] = []
            for u in raw:
                u_clean = u.replace("&amp;", "&").split("&amp;")[0]
                if u_clean not in seen:
                    seen.add(u_clean)
                    clean_urls.append(u_clean)
                if len(clean_urls) >= count:
                    break
            return clean_urls
    except Exception as e:
        logger.warning(f"No se pudieron obtener miniaturas: {e}")
        return []


def _fetch_live_web_snippets(query: str, max_results: int = 10) -> List[Dict[str, str]]:
    """
    Fallback rápido y confiable de búsqueda web en vivo ($0, sin Playwright).
    Prueba Bing RSS primero y, si un servidor en la nube (Render) recibe 0 ítems,
    cae automáticamente a Google News RSS Perú.
    """
    import httpx
    import xml.etree.ElementTree as ET
    from urllib.parse import quote_plus

    q = f"{query} Peru" if "peru" not in query.lower() and "perú" not in query.lower() else query
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "es-PE,es;q=0.9",
    }
    rss_urls = [
        f"https://www.bing.com/search?q={quote_plus(q)}&format=rss",
        f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=es-419&gl=PE&ceid=PE:es-419",
    ]

    for url in rss_urls:
        results: List[Dict[str, str]] = []
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True) as client:
                r = client.get(url, headers=headers)
                if r.status_code != 200 or "<item" not in r.text.lower():
                    continue
                root = ET.fromstring(r.text)
                for item in root.findall(".//item")[: max_results * 2]:
                    title = (item.findtext("title") or "").strip()
                    href = (item.findtext("link") or "").strip()
                    snippet = re.sub(r"<[^>]+>", " ", (item.findtext("description") or "")).strip()
                    if not title or not (href.startswith("http://") or href.startswith("https://")):
                        continue
                    href_low = href.lower()
                    if any(bad in href_low for bad in ("bing.com/relatedsearch", "bing.com/search", "bing.com/aclick", "google.com/search")):
                        continue
                    results.append({
                        "title": title,
                        "url": href,
                        "domain": _extract_domain(href),
                        "snippet": snippet[:220],
                    })
                    if len(results) >= max_results:
                        break
            if results:
                return results
        except Exception as e:
            logger.warning(f"Fallback RSS ({url[:35]}) falló: {e}")
    return []


def _extract_price_from_text(text: str) -> tuple:
    """Extrae precio y moneda (USD o PEN) desde título/snippet web."""
    if not text:
        return 0.0, "PEN"
    # USD: US$ 15,500 | USD 15,500 | $ 15,500
    m_usd = re.search(r"(?:US\$|USD|\$)\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)", text, re.IGNORECASE)
    if m_usd:
        raw = m_usd.group(1).replace(",", "")
        try:
            val = float(raw)
            if val > 0:
                return val, "USD"
        except Exception:
            pass
    # PEN: S/ 1,250.00 | S/. 1250
    m_pen = re.search(r"S/\.?\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)", text, re.IGNORECASE)
    if m_pen:
        raw = m_pen.group(1).replace(",", "")
        try:
            val = float(raw)
            if val > 0:
                return val, "PEN"
        except Exception:
            pass
    return 0.0, "PEN"


def search_with_google_ai(
    query: str,
    db: Optional[Session] = None,
    max_price: Optional[float] = None,
    min_margin_percent: Optional[float] = None,
    commission_percent: float = 12.0,
    image_filename: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ejecuta una búsqueda en vivo con Google Search Grounding vía Gemini API.
    Devuelve:
      - google_ai_answer: respuesta completa estilo Google IA (resumen de mercado en Perú, precios, consejos)
      - google_sources: enlaces reales verificados de Google Search
      - resultados: oportunidades estructuradas compatibles con KipuStock (+ Sumar al Lote / Publicar en Tienda)
      - price_summary: mínimo, promedio y máximo detectados
    """
    t0 = time.perf_counter()
    clean_query = (query or "").strip()
    if not clean_query:
        return {
            "resultados": [],
            "google_ai_answer": "Escribe un producto, modelo o vehículo (o sube una foto) para buscar con la IA de Google.",
            "google_sources": [],
            "search_queries_used": [],
            "price_summary": None,
            "alerta_inventario": None,
            "estado_tiendas": [],
            "response_time_ms": 0,
            "ai_status": "empty",
            "ai_message": "Consulta vacía",
        }

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "tu_api_key_gratuita_de_google_ai_studio":
        return {
            "resultados": [],
            "google_ai_answer": (
                "⚠️ Falta configurar `GEMINI_API_KEY` en tu archivo `.env` para activar el Buscador con IA de Google. "
                "Puedes obtener una clave gratuita en https://aistudio.google.com/."
            ),
            "google_sources": [],
            "search_queries_used": [],
            "price_summary": None,
            "alerta_inventario": _check_inventory_match(db, clean_query),
            "estado_tiendas": [],
            "response_time_ms": int((time.perf_counter() - t0) * 1000),
            "ai_status": "no_key",
            "ai_message": "GEMINI_API_KEY no configurada",
        }

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)

    prompt = f"""Eres el asistente de búsqueda e inteligencia comercial de KipuStock en Perú.
Usa Google Search en vivo para investigar esta consulta en el mercado peruano (y referencias internacionales si aplica):

Consulta: "{clean_query}"

Responde en español con EXACTAMENTE estas dos partes:

PARTE 1 — RESPUESTA GOOGLE IA (clara, concisa, en texto normal con viñetas):
- Qué es el producto o vehículo buscado y sus características clave.
- Rango de precios reales encontrados hoy en Perú (en Soles S/ o Dólares US$ si es un vehículo).
- Dónde se encuentra más barato / mejores fuentes actuales.
- Recomendación práctica de precio de compra y precio sugerido de reventa para KipuStock.

PARTE 2 — BLOQUE JSON ESTRUCTURADO (obligatorio, envuelto en ```json ... ```) con hasta 8 opciones reales encontradas en tu búsqueda:
```json
{{
  "moneda_principal": "PEN",
  "precio_minimo": 0,
  "precio_promedio": 0,
  "precio_maximo": 0,
  "precio_venta_recomendado": 0,
  "items": [
    {{
      "titulo": "Nombre exacto del producto o vehículo encontrado",
      "tienda": "Nombre de la tienda, portal o concesionario (ej. Mercado Libre, Falabella, NeoAuto, Sodimac, etc.)",
      "precio_compra": 150.0,
      "moneda": "PEN",
      "precio_referencia_venta": 210.0,
      "url": "https://enlace-real-si-aparece-en-resultados-o-vacio",
      "resumen": "Breve detalle (ej. nuevo, año/km si es auto, envío gratis, garantía)"
    }}
  ]
}}
```
Reglas estrictas:
- Usa solo precios y datos reales de la búsqueda en Google; si no encuentras un precio exacto para un ítem, omítelo o indica el precio real de referencia encontrado.
- Si el artículo es un auto/vehículo y los precios están en USD, pon `"moneda": "USD"` y `"moneda_principal": "USD"`.
- No inventes URLs falsas; si no tienes la URL exacta, deja `"url": ""` (el sistema adjuntará automáticamente las fuentes verificadas de Google).
"""

    raw_text = ""
    used_model = None
    grounding_sources: List[Dict[str, str]] = []
    search_queries_used: List[str] = []
    last_error = ""

    for model_name in MODEL_CASCADE:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.2,
                ),
            )
            raw_text = (response.text or "").strip()
            used_model = model_name

            # Extraer fuentes reales verificadas de Google Search Grounding
            try:
                cand = response.candidates[0] if response.candidates else None
                gm = getattr(cand, "grounding_metadata", None) if cand else None
                if gm:
                    wsq = getattr(gm, "web_search_queries", None) or []
                    search_queries_used = [str(q) for q in wsq if q]
                    chunks = getattr(gm, "grounding_chunks", None) or []
                    seen_urls = set()
                    for ch in chunks:
                        web = getattr(ch, "web", None)
                        if not web:
                            continue
                        u = str(getattr(web, "uri", "") or "").strip()
                        t = str(getattr(web, "title", "") or "").strip()
                        if u and u not in seen_urls:
                            seen_urls.add(u)
                            grounding_sources.append({
                                "title": t or _extract_domain(u),
                                "url": u,
                                "domain": _extract_domain(u),
                            })
            except Exception as e_gm:
                logger.warning(f"No se pudo leer grounding_metadata: {e_gm}")

            if raw_text:
                break
        except Exception as e:
            last_error = str(e)
            logger.warning(f"Modelo {model_name} falló en Google AI Search: {e}")
            continue

    # Tier 2: Si Grounding dio 429/error, usar búsqueda web en vivo + análisis IA (sin grounding) o resumen estructurado
    if not raw_text:
        web_hits = _fetch_live_web_snippets(clean_query, max_results=10)
        if web_hits:
            grounding_sources = [
                {"title": h["title"], "url": h["url"], "domain": h["domain"]}
                for h in web_hits
            ]
            snippets_ctx = "\n".join(
                f"- {h['title']} ({h['domain']}): {h['snippet']} | URL: {h['url']}"
                for h in web_hits
            )
            # Intentar resumir con Gemini sin grounding tool (usa cuota estándar)
            for model_name in MODEL_CASCADE:
                try:
                    r2 = client.models.generate_content(
                        model=model_name,
                        contents=f"{prompt}\n\nResultados web reales encontrados ahora mismo:\n{snippets_ctx}",
                        config=types.GenerateContentConfig(temperature=0.2),
                    )
                    if r2.text and r2.text.strip():
                        raw_text = r2.text.strip()
                        used_model = f"{model_name} + Web"
                        break
                except Exception as e2:
                    last_error = str(e2)
                    continue

            # Si incluso Gemini estándar está en 429, construir respuesta limpia con los resultados web reales
            if not raw_text:
                comm_pct = float(commission_percent if commission_percent is not None else 12.0)
                uploaded_url = _normalize_image_url(image_filename)
                thumbs = _fetch_product_thumbnails(clean_query, count=len(web_hits))
                fallback_items = []
                prices_found = []
                detected_curr = "PEN"
                for idx_w, h in enumerate(web_hits):
                    price_val, mon = _extract_price_from_text(f"{h['title']} {h['snippet']}")
                    if price_val > 0:
                        prices_found.append(price_val)
                        detected_curr = mon
                    venta_sug = round(price_val * 1.2, 2) if price_val > 0 else 0.0
                    com_m = round(venta_sug * (comm_pct / 100.0), 2)
                    gan = round(venta_sug - price_val - com_m, 2) if price_val > 0 else 0.0
                    marg = round((gan / price_val) * 100.0, 1) if price_val > 0 else 0.0
                    foto_local = _build_item_thumbnail(h["title"], thumbs, idx_w, uploaded_url)
                    fallback_items.append({
                        "id": f"web_{len(fallback_items) + 1}_{int(time.time())}",
                        "nombre": h["title"],
                        "titulo": h["title"],
                        "sitio": h["domain"],
                        "tienda": h["domain"],
                        "precio_compra": round(price_val, 2),
                        "precio_referencia_venta": venta_sug,
                        "comision_percent": comm_pct,
                        "costo_comision": com_m,
                        "comision_monto": com_m,
                        "margen_neto": gan,
                        "ganancia_neta": gan,
                        "margen_porcentaje": marg,
                        "margen_neto_porcentaje": marg,
                        "moneda": mon,
                        "envio": "Envío / Recojo en tienda",
                        "calificacion": "Fuente Web Verificada",
                        "url": h["url"],
                        "url_compra": h["url"],
                        "sitio_url": h["url"],
                        "foto_url": foto_local,
                        "imagen_url": foto_local,
                        "resumen": h["snippet"],
                        "es_oportunidad": gan > 0,
                        "fuente": "Búsqueda Web en Vivo",
                    })

                price_summary = None
                summary_line = f"Se encontraron {len(web_hits)} resultados reales en la web para \"{clean_query}\"."
                if prices_found:
                    sym = "US$" if detected_curr == "USD" else "S/"
                    p_min = round(min(prices_found), 2)
                    p_avg = round(sum(prices_found) / len(prices_found), 2)
                    p_max = round(max(prices_found), 2)
                    price_summary = {
                        "moneda": detected_curr,
                        "minimo": p_min,
                        "promedio": p_avg,
                        "maximo": p_max,
                        "venta_recomendada": round(p_avg * 1.15, 2),
                    }
                    summary_line += f"\n• Rango de precios detectados: {sym} {p_min:,.0f} a {sym} {p_max:,.0f} (promedio {sym} {p_avg:,.0f})."
                summary_line += "\n• Nota: tu API Key gratuita de Gemini alcanzó su límite temporal (429), así que te mostramos los resultados web reales en vivo y el acceso directo al Modo IA de Google."

                return {
                    "resultados": fallback_items,
                    "google_ai_answer": summary_line,
                    "google_sources": grounding_sources,
                    "search_queries_used": [clean_query],
                    "price_summary": price_summary,
                    "alerta_inventario": _check_inventory_match(db, clean_query),
                    "estado_tiendas": [
                        {
                            "tienda": "Búsqueda Web en Vivo",
                            "estado": "ok",
                            "cantidad": len(fallback_items),
                            "fuentes": len(grounding_sources),
                        }
                    ],
                    "response_time_ms": int((time.perf_counter() - t0) * 1000),
                    "from_cache": False,
                    "ai_status": "ok",
                    "ai_message": f"Web en Vivo · {len(grounding_sources)} fuentes (cuota Gemini 429)",
                }

    if not raw_text:
        from urllib.parse import quote_plus
        q_enc = quote_plus(clean_query)
        q_pe = quote_plus(f"{clean_query} precio Peru")
        is_quota = "429" in last_error or "RESOURCE_EXHAUSTED" in last_error
        friendly_msg = (
            "⏳ Tu clave gratuita de Google Gemini alcanzó temporalmente su límite de consultas por minuto/día (429).\n"
            "• Espera 1 minuto y vuelve a intentar, o abre directamente el **Modo IA de Google** o los portales de Perú abajo.\n"
            "• Cuando encuentres el producto en cualquiera de estos enlaces, copia el link y pégalo en **🔗 Extraer Producto** para pasarlo en 1 clic a tu stock o Bajo Pedido."
            if is_quota
            else f"⚠️ Google IA no respondió en este momento. Usa los accesos directos de abajo para ver precios en vivo de \"{clean_query}\"."
        )
        direct_sources = [
            {"title": f"✨ Modo IA de Google: {clean_query}", "url": f"https://www.google.com/search?udm=50&q={q_pe}", "domain": "google.com"},
            {"title": f"🛒 Google Shopping Perú: {clean_query}", "url": f"https://www.google.com/search?tbm=shop&q={q_pe}", "domain": "google.com"},
            {"title": f"📦 Mercado Libre Perú: {clean_query}", "url": f"https://listado.mercadolibre.com.pe/{q_enc}", "domain": "mercadolibre.com.pe"},
            {"title": f"🛍️ Falabella Perú: {clean_query}", "url": f"https://www.falabella.com.pe/falabella-pe/search?Ntt={q_enc}", "domain": "falabella.com.pe"},
            {"title": f"🚗 NeoAuto Perú: {clean_query}", "url": f"https://neoauto.com/venta-de-autos-usados?q={q_enc}", "domain": "neoauto.com"},
        ]
        return {
            "resultados": [],
            "google_ai_answer": friendly_msg,
            "google_sources": direct_sources,
            "search_queries_used": [clean_query],
            "price_summary": None,
            "alerta_inventario": _check_inventory_match(db, clean_query),
            "estado_tiendas": [],
            "response_time_ms": int((time.perf_counter() - t0) * 1000),
            "ai_status": "quota" if is_quota else "error",
            "ai_message": "Límite temporal de Gemini gratuito (espera 1 min o usa los enlaces directos)" if is_quota else "Aviso Google IA",
        }

    # Separar texto de respuesta IA (Parte 1) del bloque JSON (Parte 2)
    parsed = _parse_json_block(raw_text) or {}
    ai_answer_clean = re.sub(r"```json.*?```", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
    ai_answer_clean = re.sub(r"PARTE\s*1\s*[—:-]?\s*(RESPUESTA\s*GOOGLE\s*IA)?", "", ai_answer_clean, flags=re.IGNORECASE)
    ai_answer_clean = re.sub(r"PARTE\s*2\s*[—:-]?.*", "", ai_answer_clean, flags=re.DOTALL | re.IGNORECASE).strip()
    if not ai_answer_clean:
        ai_answer_clean = raw_text.strip()

    # Construir lista de resultados compatibles con KipuStock
    resultados: List[Dict[str, Any]] = []
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    comm_pct = float(commission_percent if commission_percent is not None else 12.0)
    uploaded_url = _normalize_image_url(image_filename)
    thumbs = _fetch_product_thumbnails(clean_query, count=max(6, len(raw_items)))

    # Construir URL directa y exacta para cada producto/tienda (NUNCA asignar un enlace aleatorio ajeno)
    def _build_exact_store_url(tienda_name: str, product_title: str) -> str:
        from urllib.parse import quote_plus, quote
        t_low = (tienda_name or "").lower()
        q_prod = (product_title or clean_query).strip()
        q_plus = quote_plus(q_prod)
        q_slug = quote(re.sub(r"\s+", "-", q_prod.lower()))

        # 1. Si hay una fuente verificada cuyo dominio coincide con la tienda Y su título coincide con el producto
        prod_words = [w for w in re.findall(r"[a-z0-9áéíóúñ]{4,}", q_prod.lower()) if w not in ("peru", "perú", "para", "mujer", "hombre")]
        for src in grounding_sources:
            dom = src["domain"].lower()
            src_u = src["url"]
            if any(bad in src_u.lower() for bad in ("bing.com/", "google.com/search")):
                continue
            store_token = re.sub(r"[^a-z0-9]", "", t_low.split()[0]) if t_low.split() else ""
            if store_token and len(store_token) >= 4 and store_token in dom:
                if not prod_words or any(w in src["title"].lower() or w in src_u.lower() for w in prod_words[:3]):
                    return src_u

        # 2. Enlace directo de búsqueda exacta del producto en la tienda correspondiente (Perú)
        if "ripley" in t_low:
            return f"https://simple.ripley.com.pe/search/{quote(q_prod)}?sort=score&page=1"
        if "falabella" in t_low:
            return f"https://www.falabella.com.pe/falabella-pe/search?Ntt={q_plus}"
        if "mercado libre" in t_low or "mercadolibre" in t_low:
            return f"https://listado.mercadolibre.com.pe/{q_slug}"
        if "oechsle" in t_low:
            return f"https://www.oechsle.pe/{quote(q_prod)}?_q={q_plus}&map=ft"
        if "sodimac" in t_low:
            return f"https://www.sodimac.com.pe/sodimac-pe/buscar?Ntt={q_plus}"
        if "promart" in t_low:
            return f"https://www.promart.pe/{quote(q_prod)}?_q={q_plus}&map=ft"
        if "plazavea" in t_low or "plaza vea" in t_low:
            return f"https://www.plazavea.com.pe/search/?_query={q_plus}"
        if "neoauto" in t_low:
            return f"https://neoauto.com/venta-de-autos-usados?q={q_plus}"
        if "amazon" in t_low:
            return f"https://www.amazon.com/s?k={q_plus}"
        if "aliexpress" in t_low:
            return f"https://es.aliexpress.com/wholesale?SearchText={q_plus}"
        return f"https://www.google.com/search?q={quote_plus(f'{q_prod} {tienda_name} Peru')}"

    for idx, it in enumerate(raw_items):
        if not isinstance(it, dict):
            continue
        titulo = str(it.get("titulo") or "").strip()
        if not titulo:
            continue
        tienda = str(it.get("tienda") or "Google Search").strip()
        moneda = str(it.get("moneda") or parsed.get("moneda_principal") or "PEN").upper()
        try:
            precio_compra = float(it.get("precio_compra") or 0)
        except Exception:
            precio_compra = 0.0
        try:
            precio_venta = float(it.get("precio_referencia_venta") or parsed.get("precio_venta_recomendado") or 0)
        except Exception:
            precio_venta = 0.0

        if precio_venta <= 0 and precio_compra > 0:
            precio_venta = round(precio_compra * 1.25, 2)

        comision_monto = round(precio_venta * (comm_pct / 100.0), 2)
        ganancia_neta = round(precio_venta - precio_compra - comision_monto, 2)
        margen_pct = round((ganancia_neta / precio_compra) * 100.0, 1) if precio_compra > 0 else 0.0

        if max_price is not None and precio_compra > max_price:
            continue
        if min_margin_percent is not None and margen_pct < min_margin_percent:
            continue

        item_url = str(it.get("url") or "").strip()
        is_bad_url = any(bad in item_url.lower() for bad in ("bing.com/", "google.com/search", "example.com"))
        if not (item_url.startswith("http://") or item_url.startswith("https://")) or is_bad_url:
            item_url = _build_exact_store_url(tienda, titulo)

        item_id = f"gai_{idx + 1}_{int(time.time())}"
        foto_local = _build_item_thumbnail(titulo, thumbs, idx, uploaded_url)
        resumen_txt = str(it.get("resumen") or "").strip()
        resultados.append({
            "id": item_id,
            "nombre": titulo,
            "titulo": titulo,
            "sitio": tienda,
            "tienda": tienda,
            "precio_compra": round(precio_compra, 2),
            "precio_referencia_venta": round(precio_venta, 2),
            "comision_percent": comm_pct,
            "costo_comision": comision_monto,
            "comision_monto": comision_monto,
            "margen_neto": ganancia_neta,
            "ganancia_neta": ganancia_neta,
            "margen_porcentaje": margen_pct,
            "margen_neto_porcentaje": margen_pct,
            "moneda": moneda,
            "envio": resumen_txt[:42] if resumen_txt else "Envío / Recojo en tienda",
            "calificacion": "Google IA Verificado",
            "url": item_url,
            "url_compra": item_url,
            "sitio_url": item_url,
            "foto_url": foto_local,
            "imagen_url": foto_local,
            "resumen": resumen_txt,
            "es_oportunidad": ganancia_neta > 0,
            "fuente": "Google AI Search",
        })

    price_summary = {
        "moneda": str(parsed.get("moneda_principal") or "PEN").upper(),
        "minimo": parsed.get("precio_minimo"),
        "promedio": parsed.get("precio_promedio"),
        "maximo": parsed.get("precio_maximo"),
        "venta_recomendada": parsed.get("precio_venta_recomendado"),
    }

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "resultados": resultados,
        "google_ai_answer": ai_answer_clean,
        "google_sources": grounding_sources,
        "search_queries_used": search_queries_used,
        "price_summary": price_summary,
        "alerta_inventario": _check_inventory_match(db, clean_query),
        "estado_tiendas": [
            {
                "tienda": "Google IA (Búsqueda en Vivo)",
                "estado": "ok",
                "cantidad": len(resultados),
                "fuentes": len(grounding_sources),
                "modelo": used_model,
            }
        ],
        "response_time_ms": elapsed_ms,
        "from_cache": False,
        "ai_status": "ok",
        "ai_message": f"Google IA ({used_model}) · {len(grounding_sources)} fuentes web consultadas",
    }
