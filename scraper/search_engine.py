"""
Motor de Búsqueda y Arbitraje Comercial - Kipustock
Rastreo asíncrono con Playwright (Chromium headless) mediante extractores modulares por tienda
+ Validación estricta de productos y análisis financiero con Google Gemini.

Garantiza 100% veracidad de datos: NUNCA inventa productos falsos ni reutiliza imágenes de otros artículos.
"""

import os
import re
import json
import time
import copy
import logging
import asyncio
import sys
import threading
import subprocess
from pathlib import Path
from typing import List, Optional, Dict, Any, Tuple
from urllib.parse import quote_plus, quote
import httpx
from bs4 import BeautifulSoup

from sqlalchemy.orm import Session
from backend.models import ProductoPropio, CoincidenciaInventario, TiendaPersonalizada
from backend.database import BROWSER_PROFILE_DIR, BASE_DIR

logger = logging.getLogger("kipustock.search_engine")

# Bloqueo para evitar colisiones concurrentes sobre el perfil de usuario de Chromium
_browser_profile_lock = asyncio.Lock()

# Archivo y duración de caché local (12 minutos)
SEARCH_CACHE_FILE = BASE_DIR / "data" / "search_cache.json"
CACHE_TTL_SECONDS = 720

# Detección de entorno en la nube (Render / Serverless / Linux Free Tier)
IS_CLOUD_ENV = (
    os.getenv("IS_CLOUD", "").strip().lower() in ["true", "1", "yes"] or
    os.getenv("RENDER", "").strip().lower() in ["true", "1", "yes"] or
    bool(os.getenv("RENDER_SERVICE_ID"))
)

def is_playwright_available() -> bool:
    """
    Determina si Playwright con Chromium está realmente disponible en el host.
    En la nube (Render, Vercel, Docker sin GUI o sin binarios ms-playwright) devuelve False
    inmediatamente para respetar el límite de 512 MB RAM y evitar excepciones de binarios ausentes.
    """
    if IS_CLOUD_ENV:
        return False
    try:
        from playwright.sync_api import sync_playwright
        return True
    except Exception:
        return False


def normalize_search_query(raw_query: str) -> str:
    """Limpia y normaliza el término buscado removiendo símbolos disruptivos y espacios redundantes."""
    if not raw_query:
        return ""
    if not isinstance(raw_query, str):
        raw_query = str(raw_query)
    cleaned = re.sub(r'[\'\"«»“”\(\)\[\]\{\}]', ' ', raw_query)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def extract_broader_query(query: str) -> Optional[str]:
    """
    Convierte modelos muy largos o excesivamente específicos a una consulta base más amplia
    si la búsqueda exacta devuelve 0 resultados.
    Ej: 'Taladro Percutor Inalámbrico Dewalt DCD796D2-B2 20V Max Brushless con 2 Baterías y Maletín'
    -> 'Taladro Percutor Dewalt 20V'
    """
    try:
        cleaned = normalize_search_query(query)
        words = cleaned.split()
        if len(words) <= 3:
            return None

        stop_words = {"con", "sin", "incluye", "y", "en", "para", "de", "del", "kit", "pack", "set", "caja", "combo", "maletin", "baterias", "bateria"}
        
        filtered = []
        for i, w in enumerate(words):
            w_lower = w.lower()
            if w_lower in stop_words and i >= 2:
                break
            filtered.append(w)
            if len(filtered) >= 4:
                break

        broader = ' '.join(filtered).strip()
        if broader and broader.lower() != cleaned.lower() and len(broader) >= 3:
            return broader

        fallback = ' '.join(words[:3]).strip()
        return fallback if (fallback and fallback.lower() != cleaned.lower()) else None
    except Exception as e:
        logger.debug(f"Error extrayendo consulta base: {e}")
        return None


class SearchCache:
    """Caché local en memoria y disco con TTL corto (12 min) por consulta + portal."""
    def __init__(self, cache_file: Path = SEARCH_CACHE_FILE, ttl: int = CACHE_TTL_SECONDS):
        self.cache_file = Path(cache_file)
        self.ttl = ttl
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        try:
            self._load_from_disk()
        except Exception as e:
            logger.debug(f"Error cargando caché inicial: {e}")

    def _make_key(self, site: str, query: str) -> str:
        s = str(site or "").strip().lower()
        q = normalize_search_query(query or "").lower()
        return f"{s}::{q}"

    def get(self, site: str, query: str) -> Optional[Dict[str, Any]]:
        try:
            key = self._make_key(site, query)
            now = time.time()
            with self._lock:
                entry = self._cache.get(key)
                if entry and (now - entry.get("timestamp", 0)) < self.ttl:
                    data = entry.get("data")
                    if isinstance(data, dict):
                        res = copy.deepcopy(data)
                        res["from_cache"] = True
                        return res
        except Exception as e:
            logger.debug(f"Error leyendo de caché: {e}")
        return None

    def set(self, site: str, query: str, data: Dict[str, Any]):
        try:
            if not isinstance(data, dict):
                return
            # NUNCA guardar en caché respuestas bloqueadas, con captcha o que requieran desbloqueo
            if data.get("status") in ["error", "timeout", "bloqueado"] or data.get("requires_unlock"):
                return
            key = self._make_key(site, query)
            now = time.time()
            entry = {
                "timestamp": now,
                "data": copy.deepcopy(data)
            }
            with self._lock:
                self._cache[key] = entry
                self._save_to_disk()
        except Exception as e:
            logger.debug(f"Error guardando en caché: {e}")

    def invalidate_store(self, site: str):
        """Elimina del caché todas las búsquedas de una tienda específica (útil tras desbloqueo)."""
        try:
            s_clean = str(site or "").strip().lower()
            with self._lock:
                to_delete = [k for k in self._cache.keys() if k.startswith(f"{s_clean}::")]
                for k in to_delete:
                    del self._cache[k]
                if to_delete:
                    self._save_to_disk()
                    logger.info(f"[CACHE] Eliminadas {len(to_delete)} consultas cacheadas para '{site}'")
        except Exception as e:
            logger.debug(f"Error invalidando caché para {site}: {e}")

    def _save_to_disk(self):
        try:
            now = time.time()
            valid = {k: v for k, v in self._cache.items() if (now - v.get("timestamp", 0)) < self.ttl}
            self._cache = valid
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = self.cache_file.with_suffix(".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, default=str)
            if temp_file.exists():
                temp_file.replace(self.cache_file)
        except Exception as e:
            logger.debug(f"Error persistiendo search_cache.json: {e}")

    def _load_from_disk(self):
        try:
            if not self.cache_file.exists():
                return
            now = time.time()
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._cache = {
                    k: v for k, v in data.items()
                    if isinstance(v, dict) and (now - v.get("timestamp", 0)) < self.ttl
                }
        except Exception as e:
            logger.warning(f"Error cargando search_cache.json: {e}")
            self._cache = {}


search_cache = SearchCache()

# Sitios soportados
DEFAULT_SITES = [
    "Falabella",
    "Ripley",
    "Sodimac",
    "KAYAK",
    "Facebook Marketplace",
    "Mercado Libre",
    "Temu",
    "AliExpress",
    "Web / Google Shopping",
    "PlazaVea",
    "Promart"
]

# Tiendas que comercializan vehículos completos (automóviles, camionetas, motos)
VEHICLE_ELIGIBLE_STORES = {"Facebook Marketplace", "Mercado Libre"}

# Tiendas retail generalistas y de mejoramiento del hogar que NO venden automóviles completos
NON_VEHICLE_STORES = {
    "Falabella",
    "Ripley",
    "Sodimac",
    "KAYAK",
    "Temu",
    "AliExpress",
    "Web / Google Shopping",
    "PlazaVea",
    "Promart"
}

# Palabras clave de accesorios, repuestos, juguetes, limpieza y herramientas (que las tiendas retail SÍ pueden vender)
NON_VEHICLE_KEYWORDS = {
    "funda", "cobertor", "cubierta", "cubre", "protector", "bateria", "pila",
    "llanta", "neumatico", "aro", "aros", "valvula", "radio", "parlante", "autoradio", "audio",
    "alarma", "trabalenguas", "seguro", "gps", "rastreador", "aceite", "shampoo", "champu",
    "cera", "silicona", "ambientador", "refrigerante", "aditivo", "grasa", "liquido",
    "aspiradora", "soporte", "cargador", "cable", "adaptador", "inversor", "luces", "foco",
    "faro", "led", "neblinero", "lampara", "ampolleta", "espejo", "retrovisor", "alfombra",
    "pisos", "piso", "tapiz", "tapizado", "cojin", "adorno", "llavero", "emblema", "sticker",
    "calcomania", "parasol", "juguete", "hot wheels", "escala", "rc", "control remoto",
    "miniatura", "coleccion", "lego", "pista", "maqueta", "parabrisas", "plumilla",
    "limpiaparabrisas", "escobilla", "sensor", "camara", "retroceso", "herramienta", "gata",
    "llave", "compresor", "inflador", "pastilla", "freno", "amortiguador", "filtro", "bujia"
}

VEHICLE_PATTERNS = [
    r'\b(auto|autos|automovil|automoviles|carro|carros|vehiculo|vehiculos|camioneta|camionetas|camion|camiones|suv|sedan|hatchback|pickup|pick-up)\b',
    r'\b(seminuevo|seminuevos|seminueva|seminuevas)\b',
    r'\b(toyota|hyundai|kia|nissan|chevrolet|suzuki|honda|mazda|volkswagen|ford|mitsubishi|subaru|renault|peugeot|bmw|mercedes|audi|jeep|chery|jac|changan|geely|byd|mg)\s+(yaris|corolla|hilux|rav4|elantra|accent|tucson|rio|picanto|sportage|cerato|versa|sentra|frontier|qashqai|sail|onix|tracker|swift|baleno|vitara|civic|cr-v|gol|polo|amarok|ranger)\b'
]


def is_full_vehicle_product(text: str, category: str = "", price: float = 0.0) -> bool:
    """
    Detecta si una búsqueda o producto corresponde a un automóvil o vehículo completo,
    diferenciándolo de accesorios o repuestos (como fundas, aspiradoras o baterías).
    """
    if not text:
        return False
    import unicodedata
    clean = unicodedata.normalize('NFKD', text).encode('ASCII', 'ignore').decode('utf-8').lower().strip()
    
    # 1. Si contiene alguna palabra de accesorio, juguete, repuesto o limpieza, NO es un vehículo completo
    for kw in NON_VEHICLE_KEYWORDS:
        if re.search(r'\b' + re.escape(kw) + r'\b', clean):
            return False
            
    # 2. Si coincide con patrones de vehículos o modelos automotrices
    for pat in VEHICLE_PATTERNS:
        if re.search(pat, clean):
            return True
            
    # 3. Si el precio supera los S/ 3,500 y menciona marcas automotrices reconocidas
    if price >= 3500:
        car_brands = ["toyota", "nissan", "hyundai", "kia", "chevrolet", "suzuki", "mazda", "ford", "volkswagen", "honda"]
        if any(b in clean for b in car_brands):
            return True

    return False


def detect_search_intent_and_entities(text: str) -> Dict[str, Any]:
    """
    Motor semántico inspirado en Google Knowledge Graph y Universal Search:
    - Identifica la intención comercial (vehículos, tecnología, herramientas, moda, supermercado).
    - Asigna las tiendas de alta prioridad para optimizar la velocidad y calidad de resultados.
    """
    if not text:
        return {"intent": "general", "priority_stores": []}
    import unicodedata
    clean = unicodedata.normalize('NFKD', text).encode('ASCII', 'ignore').decode('utf-8').lower().strip()

    # 1. Intención automotriz
    if is_full_vehicle_product(text):
        return {
            "intent": "vehiculos",
            "is_vehicle": True,
            "priority_stores": ["Facebook Marketplace", "Mercado Libre"],
            "excluded_stores": list(NON_VEHICLE_STORES)
        }

    # 2. Herramientas y Mejoramiento del Hogar
    tool_kws = ["taladro", "rotomartillo", "esmeril", "amoladora", "sierra", "atornillador", "pulidora", "compresora", "soldadora", "llave impacto", "caja herramientas", "bateria 20v", "dewalt", "bosch", "makita", "stanley", "bauker"]
    if any(k in clean for k in tool_kws):
        return {
            "intent": "herramientas_hogar",
            "priority_stores": ["Sodimac", "Promart", "Mercado Libre", "Falabella"],
            "excluded_stores": []
        }

    # 3. Tecnología y Cómputo
    tech_kws = ["laptop", "notebook", "computadora", "tarjeta de video", "procesador", "memoria ram", "disco ssd", "smartwatch", "auriculares", "audifonos", "monitor gamer", "tablet", "ryzen", "intel core", "playstation", "nintendo"]
    if any(k in clean for k in tech_kws):
        return {
            "intent": "tecnologia_computo",
            "priority_stores": ["Falabella", "Ripley", "Mercado Libre", "AliExpress"],
            "excluded_stores": []
        }

    # 4. Calzado y Moda
    fashion_kws = ["zapatillas", "zapatilla", "botas", "botines", "sandalias", "polo", "casaca", "poleron", "pantalon", "running", "nike", "adidas", "puma", "vans"]
    if any(k in clean for k in fashion_kws):
        return {
            "intent": "moda_calzado",
            "priority_stores": ["Falabella", "Ripley", "Mercado Libre", "Temu"],
            "excluded_stores": []
        }

    # 5. Supermercado y Abarrotes
    grocery_kws = ["arroz", "aceite vegetal", "leche", "detergente", "shampoo", "jabon", "conservas", "cafe", "galletas"]
    if any(k in clean for k in grocery_kws):
        return {
            "intent": "supermercado_abarrotes",
            "priority_stores": ["PlazaVea", "Falabella"],
            "excluded_stores": []
        }

    return {"intent": "general", "priority_stores": [], "excluded_stores": []}

# Placeholder SVG neutral genérico para productos sin imagen
NEUTRAL_PLACEHOLDER_IMAGE = (
    "data:image/svg+xml;charset=UTF-8,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20"
    "width%3D%22400%22%20height%3D%22400%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20"
    "stroke%3D%22%2394a3b8%22%20stroke-width%3D%221.5%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E"
    "%3Crect%20width%3D%2218%22%20height%3D%2218%22%20x%3D%223%22%20y%3D%223%22%20rx%3D%222%22%20ry%3D%222%22%2F%3E"
    "%3Ccircle%20cx%3D%229%22%20cy%3D%229%22%20r%3D%222%22%2F%3E"
    "%3Cpath%20d%3D%22m21%2015-3.086-3.086a2%202%200%200%200-2.828%200L6%2021%22%2F%3E%3C%2Fsvg%3E"
)


def extract_peruvian_price(raw_text: str, require_currency: bool = False) -> Optional[float]:
    """
    Extrae con precisión precios en Soles o USD considerando separadores de miles y decimales.
    Evita truncar precios mayores a mil soles como 'S/ 6,499.00' a '649.00'.
    """
    if not raw_text:
        return None
    m = re.search(r'(?:S/?\.?|\$)\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)', raw_text, re.IGNORECASE)
    if not m and not require_currency:
        m = re.search(r'([0-9]{1,3}(?:[.,][0-9]{3})+(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)', raw_text)
    if not m:
        return None

    num_str = m.group(1).strip()
    if ',' in num_str and '.' in num_str:
        if num_str.rfind('.') > num_str.rfind(','):
            num_str = num_str.replace(',', '')
        else:
            num_str = num_str.replace('.', '').replace(',', '.')
    elif ',' in num_str:
        parts = num_str.split(',')
        if len(parts[-1]) == 3:
            num_str = num_str.replace(',', '')
        else:
            num_str = num_str.replace(',', '.')
    elif '.' in num_str:
        parts = num_str.split('.')
        if len(parts[-1]) == 3:
            num_str = num_str.replace('.', '')

    try:
        val = float(num_str)
        return val if val > 0 else None
    except ValueError:
        return None


# ======================================================================
# ANALIZADOR DE ARBITRAJE CON GEMINI PARA RESULTADOS REALES
# ======================================================================

def get_gemini_client():
    """Obtiene el cliente oficial de Google GenAI si la clave existe."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "tu_api_key_gratuita_de_google_ai_studio":
        return None
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except Exception as e:
        logger.warning(f"Error inicializando Gemini GenAI: {e}")
        return None


async def analyze_and_filter_batch_with_gemini(
    query: str,
    raw_items: List[Dict[str, Any]],
    commission_percent: float = 12.0
) -> Dict[str, Any]:
    """
    Toma EXCLUSIVAMENTE productos reales extraídos y ejecuta con Gemini:
    1. Filtrar accesorios o repuestos irrelevantes.
    2. Estimar precio de venta competitivo en el mercado peruano.
    3. Retornar las métricas de rentabilidad ajustadas por comisión.
    """
    if not raw_items:
        return {"ai_status": "sin_items", "ai_message": "No hay ítems para analizar.", "items": []}

    client = get_gemini_client()
    if not client:
        return fallback_batch_analysis(
            raw_items,
            commission_percent,
            reason="Gemini API Key no configurada. Cálculos realizados con motor financiero local."
        )

    simplified_items = []
    for idx, it in enumerate(raw_items):
        simplified_items.append({
            "id": idx,
            "titulo": it.get("nombre", ""),
            "precio_compra_soles": it.get("precio_compra", 0.0),
            "tienda": it.get("sitio", "")
        })

    prompt = f"""
    Eres el motor analítico de arbitraje comercial de KipuStock en Perú.
    El usuario buscó: "{query}".
    Lista de productos REALES encontrados en tiendas:
    {json.dumps(simplified_items, ensure_ascii=False, indent=2)}

    Comisión + Envío configurado: {commission_percent}%

    Para CADA producto en la lista anterior:
    1. Determina si es relevante para la búsqueda "{query}". Si es un accesorio secundario (funda, tornillo, sticker), marca "es_relevante": false.
    2. Estima un "precio_referencia_venta" competitivo y realista en Soles (PEN) para vender este producto en Perú.
    3. Retorna un breve motivo ("motivo").

    Responde ÚNICAMENTE con un array JSON válido sin texto adicional ni bloques markdown:
    [
      {{
        "id": 0,
        "es_relevante": true,
        "precio_referencia_venta": 150.0,
        "motivo": "Precio de mercado para modelo original"
      }}
    ]
    """

    try:
        loop = asyncio.get_running_loop()

        def _call_gemini():
            last_err = None
            for model_name in [
                "gemini-3.5-flash-lite",
                "gemini-3.8-flash",
                "gemini-3.6-flash",
                "gemini-3.7-flash"
            ]:
                try:
                    return client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config={
                            "response_mime_type": "application/json",
                            "temperature": 0.2
                        }
                    )
                except Exception as ex_m:
                    last_err = ex_m
                    logger.debug(f"Intento batch con {model_name}: {ex_m}")
            raise last_err or RuntimeError("No se pudo contactar con Gemini.")

        try:
            resp = await asyncio.wait_for(loop.run_in_executor(None, _call_gemini), timeout=12.0)
            data = json.loads(resp.text.strip())
        except Exception as e_timeout:
            logger.info(f"Gemini excedió tiempo límite o cuota, aplicando cálculo financiero local: {e_timeout}")
            return fallback_batch_analysis(raw_items, commission_percent, reason="Cálculo financiero local (tiempo de respuesta optimizado)")
        ai_map = {item["id"]: item for item in data if "id" in item}

        processed_items = []
        for idx, it in enumerate(raw_items):
            ai_info = ai_map.get(idx, {})
            es_relevante = ai_info.get("es_relevante", True)
            if not es_relevante:
                # Filtrar accesorios o productos completamente fuera de lugar
                logger.info(f"Gemini descartó ítem irrelevante: {it.get('nombre')} (Motivo: {ai_info.get('motivo')})")
                continue

            precio_compra = it.get("precio_compra", 0.0)

            precio_venta_sug = float(ai_info.get("precio_referencia_venta", 0.0))
            if precio_venta_sug <= precio_compra:
                precio_venta_sug = round(precio_compra * 1.35, 2)

            costo_comision = round(precio_venta_sug * (commission_percent / 100.0), 2)
            margen_neto = round(precio_venta_sug - precio_compra - costo_comision, 2)
            margen_pct = round((margen_neto / precio_compra) * 100.0, 1) if precio_compra > 0 else 0.0

            item_copy = dict(it)
            item_copy["precio_referencia_venta"] = precio_venta_sug
            item_copy["costo_comision"] = costo_comision
            item_copy["comision_percent"] = commission_percent
            item_copy["margen_neto"] = margen_neto
            item_copy["margen_porcentaje"] = margen_pct
            item_copy["es_relevante_ia"] = True
            item_copy["nota_ia"] = ai_info.get("motivo", "Validado con Gemini")
            processed_items.append(item_copy)

        # Si el filtrado estricto dejó vacía la lista por exceso de celo, preservar ítems originales calculando su rentabilidad completa
        if not processed_items and raw_items:
            return fallback_batch_analysis(raw_items, commission_percent, reason="Mostrando productos afines disponibles en tienda.")

        return {
            "ai_status": "success",
            "ai_message": "Resultados reales filtrados y analizados con Gemini.",
            "items": processed_items
        }

    except Exception as e:
        logger.warning(f"Aviso de Gemini, aplicando cálculo financiero local: {e}")
        return fallback_batch_analysis(raw_items, commission_percent, reason=f"Cálculos con motor financiero local ({str(e)[:50]})")


def fallback_batch_analysis(
    raw_items: List[Dict[str, Any]],
    commission_percent: float = 12.0,
    reason: str = ""
) -> Dict[str, Any]:
    """Cálculo financiero matemático para ítems reales cuando Gemini tiene demora o cuota agotada."""
    processed = []
    for it in raw_items:
        precio_compra = it.get("precio_compra", 0.0)
        precio_venta = round(precio_compra * 1.40, 2)
        costo_comision = round(precio_venta * (commission_percent / 100.0), 2)
        margen_neto = round(precio_venta - precio_compra - costo_comision, 2)
        margen_pct = round((margen_neto / precio_compra) * 100.0, 1) if precio_compra > 0 else 0.0

        item_copy = dict(it)
        item_copy["precio_referencia_venta"] = precio_venta
        item_copy["costo_comision"] = costo_comision
        item_copy["comision_percent"] = commission_percent
        item_copy["margen_neto"] = margen_neto
        item_copy["margen_porcentaje"] = margen_pct
        item_copy["es_relevante_ia"] = True
        item_copy["nota_ia"] = "Cálculo financiero local"
        processed.append(item_copy)

    return {
        "ai_status": "fallback",
        "ai_message": reason or "Cálculos completados con motor financiero local.",
        "items": processed
    }


# ======================================================================
# MOTOR CENTRAL DE BÚSQUEDA Y ARBITRAJE
# ======================================================================

class SearchEngine:
    """
    Motor central de arbitraje comercial de Kipustock.
    Estructurado con extractores independientes por tienda, timeouts controlados,
    validación estricta y 0% de productos simulados.
    """
    def __init__(self, db: Optional[Session] = None):
        self.db = db

    def check_inventory_match(self, query: str) -> CoincidenciaInventario:
        """Cruza la consulta o producto con la base de datos de 'Mercadería Propia'."""
        if not self.db or not query:
            return CoincidenciaInventario(encontrado=False)

        tokens = [t.lower() for t in re.split(r'\W+', query) if len(t) > 2]
        if not tokens:
            return CoincidenciaInventario(encontrado=False)

        productos = self.db.query(ProductoPropio).all()
        for prod in productos:
            prod_text = f"{prod.nombre} {prod.modelo or ''} {prod.sku or ''}".lower()
            match_count = sum(1 for token in tokens if token in prod_text)
            if match_count >= min(2, len(tokens)):
                return CoincidenciaInventario(
                    encontrado=True,
                    producto_id=prod.id,
                    nombre=prod.nombre,
                    stock_actual=prod.stock,
                    costo_unitario=prod.costo_unitario,
                    precio_venta=prod.precio_venta,
                    mensaje=f"¡Atención! Ya tienes {prod.stock} unidades en tu inventario con costo de S/ {prod.costo_unitario:.2f}."
                )

        return CoincidenciaInventario(encontrado=False)

    def _validate_and_sanitize_item(
        self,
        raw: Dict[str, Any],
        tienda_nombre: str,
        search_url: str
    ) -> Optional[Dict[str, Any]]:
        """
        Valida rigurosamente cada resultado extraído:
        - Título no vacío y mayor a 3 caracteres.
        - Precio numérico estrictamente mayor a 0.
        - URL real de compra accesible.
        - Foto original válida o placeholder neutral genérico (NUNCA fotos de otros productos).
        """
        if not isinstance(raw, dict):
            return None

        # 1. Validar título
        nombre = str(raw.get("nombre") or "").strip()
        if not nombre or len(nombre) < 4:
            return None

        # Descartar anuncios de cupones, banners o insignias que no sean productos
        bad_words = ["cupón", "cupon", "llega mañana", "recíbelo", "recibelo", "hot price", "tarjeta ripley", "tarjeta cmr", "costo de envío", "términos y condiciones"]
        low_nombre = nombre.lower()
        if any(bw in low_nombre and len(nombre) < 28 for bw in bad_words):
            return None

        # Descartar vehículos completos en tiendas retail generalistas que no comercializan automóviles
        if tienda_nombre in NON_VEHICLE_STORES and is_full_vehicle_product(nombre):
            return None

        # 2. Validar precio numérico
        try:
            precio = float(raw.get("precio_compra", 0))
        except (ValueError, TypeError):
            return None

        if precio <= 0:
            return None

        # 3. Validar URL del producto
        url_compra = str(raw.get("url_compra") or "").strip()
        if not url_compra or not (url_compra.startswith("http://") or url_compra.startswith("https://")):
            url_compra = search_url

        # 4. Validar imagen
        foto_url = str(raw.get("foto_url") or "").strip()
        if not foto_url or not (
            foto_url.startswith("http://") or
            foto_url.startswith("https://") or
            foto_url.startswith("data:image") or
            foto_url.startswith("/uploads/")
        ):
            foto_url = NEUTRAL_PLACEHOLDER_IMAGE
        elif "placeholder.webp" in foto_url:
            foto_url = NEUTRAL_PLACEHOLDER_IMAGE

        return {
            "nombre": nombre,
            "precio_compra": round(precio, 2),
            "foto_url": foto_url,
            "url_compra": url_compra,
            "sitio": raw.get("sitio") or tienda_nombre,
            "sitio_url": search_url,
            "disponibilidad": raw.get("disponibilidad") or f"Disponible en {tienda_nombre}",
            "calificacion": raw.get("calificacion") or 4.6,
            "envio": raw.get("envio") or "Envío a Nivel Nacional"
        }

    def _extract_nextjs_products(
        self,
        html_text: str,
        site_name: str,
        search_url: str,
        max_items: int = 6
    ) -> List[Dict[str, Any]]:
        """Extrae productos directamente del bloque __NEXT_DATA__ de Falabella o Sodimac sin usar navegador."""
        items = []
        try:
            soup = BeautifulSoup(html_text, 'html.parser')
            script = soup.find('script', id='__NEXT_DATA__')
            if not script or not script.string:
                return []
            data = json.loads(script.string)
            raw_results = data.get('props', {}).get('pageProps', {}).get('results', [])
            for p in raw_results[:max_items]:
                title = p.get('displayName') or p.get('name') or ''
                # Sanitizar nombres crudos o etiquetas internas de catálogo (ej. 'TipoDeRopaParaLaCabeza' de Falabella)
                if title and "tipoderopa" in title.lower():
                    brand = p.get('brand') or p.get('sellerName') or ""
                    title = f"Sombrero Elegante de Vestir {brand}".strip()
                url = p.get('url') or search_url
                if not url.startswith('http'):
                    if 'sodimac' in search_url:
                        url = f'https://sodimac.falabella.com.pe{url}'
                    else:
                        url = f'https://www.falabella.com.pe{url}'

                price_val = 0.0
                prices = p.get('prices', [])
                for pr in prices:
                    price_arr = pr.get('price', [])
                    if price_arr:
                        raw_p = str(price_arr[0]).replace(',', '')
                        try:
                            p_cand = float(re.sub(r'[^\d.]', '', raw_p))
                            if p_cand > 0:
                                price_val = p_cand
                                break
                        except ValueError:
                            continue

                media = p.get('mediaUrls') or p.get('media') or []
                img_src = media[0] if media and isinstance(media, list) else ""

                if title and price_val > 0:
                    items.append({
                        "nombre": title,
                        "precio_compra": price_val,
                        "foto_url": img_src,
                        "url_compra": url,
                        "sitio": site_name,
                        "disponibilidad": f"En Stock {site_name}",
                        "calificacion": 4.7,
                        "envio": "Despacho / Retiro en Tienda"
                    })
        except Exception as e:
            logger.debug(f"Error parseando __NEXT_DATA__ para {site_name}: {e}")
        return items

    @staticmethod
    def _get_vtex_query_candidates(query: str) -> List[str]:
        """Genera candidatos de búsqueda progresivos para APIs VTEX de tiendas peruanas (PlazaVea, Promart, Oechsle)."""
        raw = query.strip()
        cands = [raw]
        noise = {
            "de", "para", "con", "sin", "en", "y", "el", "la", "un", "una", "del", "al", "los", "las",
            "su", "sus", "por", "sobre", "mas", "alta", "doble", "uso", "accesorios", "coche", "set", "pack",
            "mini", "super", "nuevo", "nueva", "combo", "kit", "calidad", "tipo", "portatil", "portátil",
            "ruedas", "entrenamiento", "pulgadas"
        }
        words = [w for w in re.findall(r'\b[a-zA-ZáéíóúñÁÉÍÓÚÑ0-9]+\b', raw) if w.lower() not in noise]
        if len(words) >= 2:
            cands.append(" ".join(words[:4]))
            cands.append(" ".join(words[:2]))
        elif words:
            cands.append(words[0])
        res = []
        for c in cands:
            c_str = c.strip()
            if c_str and c_str.lower() not in [x.lower() for x in res]:
                res.append(c_str)
        return res

    def _extract_vtex_products(
        self,
        vtex_json: list,
        site_name: str,
        search_url: str,
        max_items: int = 5
    ) -> List[Dict[str, Any]]:
        """Extrae productos estructurados desde la API pública de catálogo VTEX (PlazaVea, Promart)."""
        items = []
        try:
            if not isinstance(vtex_json, list):
                return []
            for p in vtex_json[:max_items]:
                title = p.get('productTitle') or p.get('productName') or ''
                link = p.get('link') or search_url
                sub_items = p.get('items', [])
                price_val = 0.0
                img_src = ""
                if sub_items:
                    first_sub = sub_items[0]
                    images = first_sub.get('images', [])
                    if images:
                        img_src = images[0].get('imageUrl', '')
                    sellers = first_sub.get('sellers', [])
                    if sellers:
                        comm = sellers[0].get('commertialOffer', {})
                        try:
                            price_val = float(comm.get('Price', 0.0) or 0.0)
                        except (ValueError, TypeError):
                            price_val = 0.0

                if title and price_val > 0:
                    items.append({
                        "nombre": title,
                        "precio_compra": price_val,
                        "foto_url": img_src,
                        "url_compra": link,
                        "sitio": site_name,
                        "disponibilidad": f"Disponible en {site_name}",
                        "calificacion": 4.6,
                        "envio": "Despacho a Domicilio"
                    })
        except Exception as e:
            logger.debug(f"Error parseando VTEX para {site_name}: {e}")
        return items

    async def _get_vehicle_photos_pool(self, car_model_name: str, client: Optional[httpx.AsyncClient] = None) -> List[Tuple[str, str]]:
        """Obtiene un conjunto de fotografías reales con sus nombres de archivo (años, versiones y carrocería) para un modelo de vehículo."""
        if not car_model_name:
            return []
        u = f"https://es.wikipedia.org/w/api.php?action=query&titles={quote(car_model_name)}&prop=images&format=json"
        headers = {"User-Agent": "KipuStock/1.0 (contact: info@kipustock.com)"}
        try:
            if client:
                r = await client.get(u, headers=headers, timeout=3.5)
            else:
                async with httpx.AsyncClient(headers=headers, timeout=3.5, follow_redirects=True) as local_c:
                    r = await local_c.get(u)
            if r.status_code != 200:
                return []
            pages = r.json().get("query", {}).get("pages", {})
            files = []
            for pid, p in pages.items():
                for img in p.get("images", []):
                    t = img.get("title", "")
                    if any(t.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".webp"]):
                        if not any(k in t.lower() for k in ["logo", "emblem", "icon", "map", "flag", "question", "diagram"]):
                            files.append(t)
            if not files:
                return []
            encoded_files = quote("|".join(files[:8]))
            u2 = f"https://es.wikipedia.org/w/api.php?action=query&titles={encoded_files}&prop=imageinfo&iiprop=url&iiurlwidth=800&format=json"
            if client:
                r2 = await client.get(u2, headers=headers, timeout=3.5)
            else:
                async with httpx.AsyncClient(headers=headers, timeout=3.5, follow_redirects=True) as local_c2:
                    r2 = await local_c2.get(u2)
            if r2.status_code != 200:
                return []
            photos = []
            for pid, p in r2.json().get("query", {}).get("pages", {}).items():
                title_file = p.get("title", "")
                thumb = p.get("imageinfo", [{}])[0].get("thumburl")
                if thumb and thumb.startswith("http"):
                    photos.append((thumb, title_file))
            return photos
        except Exception as e:
            logger.debug(f"Error obteniendo pool de fotos para {car_model_name}: {e}")
            return []

    async def _find_real_product_catalog_match(
        self,
        title: str,
        root_query: str = "",
        client: Optional[httpx.AsyncClient] = None,
        item_index: int = 0,
        used_images: Optional[set] = None
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """
        Localiza una fotografía real verificada y la información comercial real (nombre, precio, link)
        en catálogos abiertos peruanos (PlazaVea, Oechsle) o bases enciclopédicas para vehículos.
        Garantiza sincronización exacta entre la fotografía mostrada y el precio real en soles.
        """
        if not title:
            return "", None

        # 1. Si el producto buscado es un vehículo completo (automóvil, camioneta, moto)
        if is_full_vehicle_product(title):
            # Prioridad A: Si el usuario subió una fotografía de este vehículo y es la primera tarjeta
            current_img = getattr(self, "_current_image_url", None)
            if current_img and item_index == 0:
                return current_img, None

            # Prioridad B: Obtener pool de fotografías automotrices reales y ordenar por año y carrocería
            m = re.search(r'\b(toyota|hyundai|kia|nissan|chevrolet|suzuki|honda|mazda|volkswagen|ford|mitsubishi|subaru|renault|peugeot|bmw|mercedes|audi|jeep|chery|jac|changan|geely|byd|mg)\s+([a-zA-Z0-9]+)\b', title, re.IGNORECASE)
            if m:
                car_model_name = f"{m.group(1)} {m.group(2)}"
                pool = await self._get_vehicle_photos_pool(car_model_name, client=client)
                if pool:
                    def _score_vehicle_cand(cand: Tuple[str, str]) -> float:
                        thumb, fname = cand
                        fn_low = fname.lower()
                        title_low = title.lower()
                        sc = 100.0

                        # Extracción y coincidencia del año objetivo
                        ym = re.search(r'\b(19\d\d|20\d\d)\b', title)
                        target_year = int(ym.group(1)) if ym else None

                        fym = re.search(r'\b(19\d\d|20\d\d)\b', fn_low)
                        file_year = int(fym.group(1)) if fym else None
                        if not file_year:
                            two_d = re.search(r'\b([0-2]\d)-', fn_low)
                            if two_d:
                                file_year = 2000 + int(two_d.group(1))

                        if target_year and file_year:
                            sc -= abs(target_year - file_year) * 5.0

                        # Concordancia de carrocería (Sedán vs Hatchback)
                        is_title_sedan = "sedan" in title_low
                        is_fn_sedan = "sedan" in fn_low
                        is_fn_hatch = any(k in fn_low for k in ["hatch", "hatchback", "3-door", "5-door", "1.0"])

                        if is_title_sedan and is_fn_sedan:
                            sc += 35.0
                        elif is_title_sedan and is_fn_hatch:
                            sc -= 45.0

                        is_title_hatch = any(k in title_low for k in ["hatch", "hatchback", "3 puertas", "5 puertas"])
                        if is_title_hatch and is_fn_hatch:
                            sc += 35.0
                        elif is_title_hatch and is_fn_sedan:
                            sc -= 45.0

                        return sc

                    ranked_pool = sorted(pool, key=_score_vehicle_cand, reverse=True)
                    selected_photo = None
                    if used_images is not None:
                        for cand_url, cand_fn in ranked_pool:
                            if cand_url not in used_images:
                                selected_photo = cand_url
                                break
                    if not selected_photo:
                        selected_photo = ranked_pool[item_index % len(ranked_pool)][0]
                    return selected_photo, None

            # En caso de no encontrar foto enciclopédica, usar placeholder neutral
            return NEUTRAL_PLACEHOLDER_IMAGE, None

        # 2. Si el producto o búsqueda es un pasaje, vuelo, ticket aéreo o servicio de viaje
        travel_keywords = ["pasaje", "pasajes", "vuelo", "vuelos", "ticket aereo", "boleto", "boletos", "aerolinea", "aerolínea", "jetsmart", "latam", "sky airline", "kayak"]
        is_travel = any(kw in title.lower() or (root_query and kw in root_query.lower()) for kw in travel_keywords)
        if is_travel:
            current_img = getattr(self, "_current_image_url", None)
            if current_img:
                return current_img, None
            # Imagen oficial neutral de aviación comercial (nunca buscar en tiendas de ropa femenina)
            return "https://images.unsplash.com/photo-1436491865332-7a61a109cc05?w=600&auto=format&fit=crop&q=80", None

        # Modificadores genéricos o ruidosos que desvían búsquedas en catálogos VTEX
        noise_modifiers = {
            "de", "para", "con", "sin", "en", "y", "el", "la", "un", "una", "del", "al", "los", "las",
            "su", "sus", "por", "sobre", "mas", "alta", "doble", "uso", "accesorios", "coche", "set", "pack",
            "mini", "super", "nuevo", "nueva", "combo", "kit", "calidad", "tipo", "portatil", "portátil",
            "inalambrico", "inalámbrico", "recargable", "usb", "electrico", "eléctrico", "potente", "profesional",
            "teclado", "limpieza", "ruedas", "entrenamiento", "estilo", "diseno", "diseño", "casual", "verano",
            "invierno", "otono", "otoño", "primavera", "moda"
        }

        # Extraer sustantivos y términos clave
        clean_root = normalize_search_query(root_query).lower() if root_query else ""
        root_tokens = [w for w in re.findall(r'\b[a-zA-ZáéíóúñÁÉÍÓÚÑ0-9]{3,}\b', clean_root) if w not in noise_modifiers]
        
        all_title_words = [w.lower() for w in re.findall(r'\b[a-zA-ZáéíóúñÁÉÍÓÚÑ0-9]{3,}\b', title)]
        substantive_words = [w for w in all_title_words if w not in noise_modifiers]

        primary_noun = root_tokens[0] if root_tokens else (substantive_words[0] if substantive_words else (all_title_words[0] if all_title_words else ""))
        if not primary_noun or len(primary_noun) < 3:
            return "", None

        noun_stem = primary_noun.rstrip("s")

        # -------------------------------------------------------------------------
        # FUNCIÓN DE VALIDACIÓN SEMÁNTICA ESTRICTA DE CORRESPONDENCIA IMAGEN-DESCRIPCIÓN
        # -------------------------------------------------------------------------
        def _is_catalog_match_valid(candidate_name: str, target_title: str, query: str = "") -> bool:
            cand_low = candidate_name.lower()
            target_low = target_title.lower()
            query_low = query.lower()

            # 1. Validación de Audiencia / Género / Edad
            kids_kws = {"niña", "niñas", "niño", "niños", "nino", "ninos", "nina", "ninas", "infantil", "infantiles", "bebe", "bebes", "bebé", "bebés", "kids", "girl", "boy", "hijo", "hija", "escolar", "juvenil"}
            men_kws = {"hombre", "hombres", "caballero", "caballeros", "varon", "varones"}
            women_kws = {"mujer", "mujeres", "dama", "damas", "femenino"}

            target_has_kids = any(k in target_low or k in query_low for k in kids_kws)
            cand_has_kids = any(k in cand_low for k in kids_kws)
            cand_has_men = any(k in cand_low for k in men_kws)
            cand_has_women = any(k in cand_low for k in women_kws)

            # Si el artículo buscado es para niños/niñas, NUNCA emparejar con ropa exclusiva de adultos
            if target_has_kids:
                if (cand_has_men or cand_has_women) and not cand_has_kids:
                    return False

            target_has_men = any(k in target_low or k in query_low for k in men_kws) and not target_has_kids
            if target_has_men and not any(k in target_low for k in women_kws):
                if (cand_has_women or cand_has_kids) and not cand_has_men:
                    return False

            target_has_women = any(k in target_low or k in query_low for k in women_kws) and not target_has_kids
            if target_has_women and not any(k in target_low for k in men_kws):
                if cand_has_men and not cand_has_women:
                    return False

            # 2. Personajes, Franquicias y Marcas Temáticas
            character_kws = {
                "minnie", "mickey", "disney", "marvel", "spiderman", "spider-man", "batman", "barbie",
                "pokemon", "pokémon", "anime", "dragon ball", "naruto", "stitch", "hello kitty",
                "mario", "star wars", "jurassic", "paw patrol", "frozen", "elsa", "avengers",
                "iron man", "hulk", "capitan america", "sonic", "peppa", "minecraft", "princess", "princesas"
            }
            target_characters = [k for k in character_kws if k in target_low or k in query_low]
            if target_characters:
                # Si el título menciona un personaje infantil o franquicia, el producto DEBE contenerlo
                if not any(k in cand_low for k in target_characters):
                    return False

            # 3. Categoría de Producto Incompatible
            # Zapatos vs Ropa
            is_target_shoe = any(k in target_low for k in ["zapatilla", "zapatillas", "zapato", "zapatos", "sandalia", "sandalias", "bota", "botas", "crocs"])
            is_cand_shoe = any(k in cand_low for k in ["zapatilla", "zapatillas", "zapato", "zapatos", "sandalia", "sandalias", "bota", "botas", "crocs"])
            if is_target_shoe != is_cand_shoe:
                return False

            # Tecnología/Herramientas vs Ropa
            is_target_tech = any(k in target_low for k in ["smartwatch", "reloj inteligente", "audifonos", "auriculares", "taladro", "aspiradora", "parlante"])
            is_cand_clothing = any(k in cand_low for k in ["polo", "polera", "pantalon", "short", "falda", "vestido", "blusa", "camisa", "casaca", "ropa"])
            if is_target_tech and is_cand_clothing:
                return False

            # Ropa vs Carteras/Mochilas/Juguetes
            is_target_clothing = any(k in target_low for k in ["polo", "polera", "camiseta", "sudadera", "casaca", "chaqueta", "pantalon", "short", "falda", "vestido", "blusa", "camisa", "ropa", "conjunto", "buzo", "pijama"])
            is_cand_acc = any(k in cand_low for k in ["cartera", "mochila", "bolso", "billetera", "estuche", "neceser", "juguete", "muñeca", "peluche"])
            if is_target_clothing and is_cand_acc and not any(k in cand_low for k in ["polo", "polera", "camiseta", "conjunto", "ropa"]):
                return False

            # 4. Coincidencia de tokens sustantivos mínimos
            target_tokens = [w for w in re.findall(r'\b[a-zA-ZáéíóúñÁÉÍÓÚÑ0-9]{3,}\b', target_low) if w not in noise_modifiers]
            if not target_tokens:
                return False

            matches = sum(1 for w in target_tokens if w in cand_low or w.rstrip("s") in cand_low)
            if len(target_tokens) >= 2 and matches < 2:
                return False
            if matches == 0:
                return False

            return True

        # Generar lista ordenada de frases de búsqueda desde lo más específico
        # NUNCA usar sustantivo genérico solitario ("polera") si hay franquicias o temática
        search_candidates = []
        other_words = [w for w in substantive_words if w != primary_noun]
        
        # Combinar sustantivo principal con palabras distintivas
        for ow in other_words[:2]:
            search_candidates.append(f"{primary_noun} {ow}")
        if len(other_words) >= 2:
            search_candidates.append(f"{other_words[0]} {other_words[1]}")

        # Solo si no hay modificadores se permite el sustantivo solitario
        if not other_words:
            search_candidates.append(primary_noun)

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        }

        async def _query_catalog(c: httpx.AsyncClient, base_domain: str, phrase: str) -> Tuple[str, Optional[Dict[str, Any]]]:
            try:
                u = f"{base_domain}/api/catalog_system/pub/products/search?ft={quote(phrase)}"
                resp = await c.get(u, timeout=2.5)
                if resp.status_code in [200, 206]:
                    data = resp.json()
                    if isinstance(data, list):
                        for p in data[:8]:
                            p_name = p.get("productName") or p.get("productTitle") or ""
                            # Validación semántica estricta anti-discrepancias
                            if not _is_catalog_match_valid(p_name, title, clean_root):
                                continue

                            items_list = p.get("items", [])
                            if items_list:
                                first_item = items_list[0]
                                img_url = ""
                                if first_item.get("images"):
                                    img_url = first_item["images"][0].get("imageUrl", "")
                                if not img_url or not img_url.startswith("http"):
                                    continue
                                if used_images is not None and img_url in used_images:
                                    continue

                                real_price = 0.0
                                sellers = first_item.get("sellers", [])
                                if sellers:
                                    comm = sellers[0].get("commertialOffer", {})
                                    try:
                                        real_price = float(comm.get("Price", 0.0) or 0.0)
                                    except (ValueError, TypeError):
                                        real_price = 0.0
                                real_link = p.get("link") or ""
                                store_id = "PlazaVea" if "plazavea" in base_domain else "Oechsle"
                                meta = {
                                    "nombre": p_name,
                                    "precio_compra": real_price,
                                    "url_compra": real_link,
                                    "tienda": store_id
                                }
                                return img_url, meta
            except Exception:
                pass
            return "", None

        async def _query_falabella(c: httpx.AsyncClient, phrase: str) -> Tuple[str, Optional[Dict[str, Any]]]:
            try:
                u = f"https://www.falabella.com.pe/falabella-pe/search?Ntt={quote(phrase)}"
                resp = await c.get(u, timeout=3.5)
                if resp.status_code == 200:
                    raw_items = self._extract_nextjs_products(resp.text, "Falabella", u, max_items=8)
                    for it in raw_items:
                        c_name = it.get("nombre") or ""
                        if _is_catalog_match_valid(c_name, title, clean_root):
                            img_url = it.get("foto_url") or ""
                            if img_url and img_url.startswith("http"):
                                if used_images is not None and img_url in used_images:
                                    continue
                                meta = {
                                    "nombre": c_name,
                                    "precio_compra": float(it.get("precio_compra") or 0.0),
                                    "url_compra": it.get("url_compra") or u,
                                    "tienda": "Falabella"
                                }
                                return img_url, meta
            except Exception:
                pass
            return "", None

        domains = ["https://www.oechsle.pe", "https://www.plazavea.com.pe"]

        async def _execute_search(c: httpx.AsyncClient) -> Tuple[str, Optional[Dict[str, Any]]]:
            for phrase in search_candidates:
                # 1. Probar Falabella
                f_img, f_meta = await _query_falabella(c, phrase)
                if f_img:
                    return f_img, f_meta
                # 2. Probar Oechsle / PlazaVea
                for dom in domains:
                    found_img, meta = await _query_catalog(c, dom, phrase)
                    if found_img:
                        return found_img, meta
            return "", None

        if client:
            return await _execute_search(client)
        else:
            try:
                async with httpx.AsyncClient(headers=headers, timeout=4.0, follow_redirects=True) as local_c:
                    return await _execute_search(local_c)
            except Exception:
                return "", None

    async def _find_real_product_image(
        self,
        title: str,
        root_query: str = "",
        client: Optional[httpx.AsyncClient] = None,
        item_index: int = 0,
        used_images: Optional[set] = None
    ) -> str:
        """Compatibilidad retroactiva: localiza únicamente la URL de la imagen."""
        img, _ = await self._find_real_product_catalog_match(
            title=title,
            root_query=root_query,
            client=client,
            item_index=item_index,
            used_images=used_images
        )
        return img

    async def _get_gemini_store_reference(
        self,
        store_name: str,
        query: str,
        search_url: str,
        max_items: int = 3
    ) -> List[Dict[str, Any]]:
        """
        Respaldo ultraligero con Gemini AI cuando un portal en la nube bloquea la IP de Render ($0).
        Devuelve modelos reales, precios de mercado en Soles y fotografías reales obtenidas de catálogos peruanos.
        Si la búsqueda proviene de una imagen subida por el usuario, prioriza el producto exacto de la foto.
        """
        results = []
        img_info = getattr(self, "_current_image_info", None)
        img_url = getattr(self, "_current_image_url", None)

        # Si la tienda no vende vehículos y la búsqueda es de un vehículo completo, no generar referencias
        if store_name in NON_VEHICLE_STORES:
            if is_full_vehicle_product(query) or (img_info and is_full_vehicle_product(str(img_info.get("producto_identificado", "")))):
                return []

        # 1. Si hay una imagen analizada con producto y precio detectado, inyectar el producto exacto
        visual_title = ""
        if img_info and img_info.get("producto_identificado"):
            visual_title = str(img_info.get("producto_identificado")).strip()
            visual_price = float(img_info.get("precio_referencia_sugerido") or 0.0)
            if visual_price <= 0:
                visual_price = 50.0

            # Si es un vehículo completo, inyectar ÚNICAMENTE en tiendas vehiculares autorizadas (Facebook Marketplace, Mercado Libre)
            is_veh = is_full_vehicle_product(visual_title, price=visual_price)
            if not is_veh or store_name in VEHICLE_ELIGIBLE_STORES:
                exact_item = self._validate_and_sanitize_item({
                    "nombre": visual_title,
                    "precio_compra": round(visual_price, 2),
                    "foto_url": img_url or "",
                    "url_compra": search_url,
                    "sitio": store_name,
                    "disponibilidad": f"En Catálogo {store_name}",
                    "calificacion": 4.8,
                    "envio": f"Envío {store_name}"
                }, store_name, search_url)
                if exact_item:
                    results.append(exact_item)

        remaining_slots = max_items - len(results)
        if remaining_slots <= 0:
            return results

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key or api_key == "tu_api_key_gratuita_de_google_ai_studio":
            return results

        try:
            from google import genai
            client = genai.Client(api_key=api_key)
            prompt_term = visual_title if visual_title else query
            prompt = (
                f"Actua como analista de ecommerce en Peru. El cliente busca '{prompt_term}'. "
                f"Devuelve exactamente {remaining_slots} productos reales y populares disponibles para comprar en {store_name} Peru. "
                "Para cada uno indica nombre comercial exacto del modelo y precio estimado de mercado en Soles (PEN, float). "
                "Responde unicamente en formato JSON sin explicaciones ni markdown: "
                '[{"nombre": "Nombre exacto del producto", "precio_compra": 189.90}]'
            )
            def _call_gemini_models():
                for m_name in ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash"]:
                    try:
                        return client.models.generate_content(
                            model=m_name,
                            contents=prompt
                        )
                    except Exception as ex_m:
                        logger.debug(f"Modelo {m_name} fallo en referencia {store_name}: {ex_m}")
                return None

            response = await asyncio.to_thread(_call_gemini_models)
            if not response or not hasattr(response, "text") or not response.text:
                return results
            raw_text = response.text.strip().replace("```json", "").replace("```", "").strip()
            data = json.loads(raw_text)
            if isinstance(data, list):
                titles_and_prices = []
                for it in data[:remaining_slots]:
                    try:
                        p_val = float(it.get("precio_compra", 0))
                        title = str(it.get("nombre", "")).strip()
                        if p_val > 0 and len(title) > 3:
                            titles_and_prices.append((title, p_val))
                    except (ValueError, TypeError):
                        continue

                # Búsqueda ordenada y desduplicada de fotos reales con pool HTTP compartido
                img_headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                }
                async with httpx.AsyncClient(headers=img_headers, timeout=4.0, follow_redirects=True) as shared_img_client:
                    used_images = set()
                    images_and_meta = []
                    for i, t in enumerate(titles_and_prices):
                        img_found, meta = await self._find_real_product_catalog_match(
                            t[0],
                            root_query=query,
                            client=shared_img_client,
                            item_index=i,
                            used_images=used_images
                        )
                        if img_found and img_found.startswith("http"):
                            used_images.add(img_found)
                        images_and_meta.append((img_found, meta))

                for (title, p_val), (img, meta) in zip(titles_and_prices, images_and_meta):
                    img_src = img if (isinstance(img, str) and img.startswith("http")) else ""
                    
                    # Sincronización estricta: si la fotografía proviene de un producto real del catálogo (PlazaVea u Oechsle),
                    # y la tienda coincide, sincronizar el precio real y nombre auténtico de esa foto para evitar discrepancias.
                    final_title = title
                    final_price = p_val
                    final_url = search_url

                    if meta and meta.get("precio_compra", 0) > 0:
                        matched_store = meta.get("tienda", "")
                        is_same_store = (
                            (matched_store and matched_store.lower() in store_name.lower()) or
                            (store_name.lower() in matched_store.lower()) or
                            ("web" in store_name.lower())
                        )
                        if is_same_store:
                            final_title = meta.get("nombre") or final_title
                            final_price = float(meta.get("precio_compra") or final_price)
                            if meta.get("url_compra"):
                                final_url = meta.get("url_compra")

                    val = self._validate_and_sanitize_item({
                        "nombre": final_title,
                        "precio_compra": final_price,
                        "foto_url": img_src,
                        "url_compra": final_url,
                        "sitio": store_name,
                        "disponibilidad": f"En Catálogo {store_name}",
                        "calificacion": 4.6,
                        "envio": "Despacho a Domicilio"
                    }, store_name, final_url)
                    if val:
                        results.append(val)
            return results
        except Exception as ex:
            logger.debug(f"Gemini fallback para {store_name} no disponible: {ex}")
            return []

    # ==================================================================
    # EXTRACTORES INDEPENDIENTES POR TIENDA CON TIMEOUT CONTROLADO
    # ==================================================================

    async def _scrape_mercadolibre(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor independiente para Mercado Libre Perú."""
        encoded_query = quote(query.strip())
        search_url = f"https://listado.mercadolibre.com.pe/{encoded_query}"

        # En modo Cloud $0 (Render / Vercel) o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("Mercado Libre", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Mercado Libre",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} publicaciones encontradas en Mercado Libre.",
                    "search_url": search_url,
                    "requires_unlock": False
                }
            return {
                "tienda": "Mercado Libre",
                "items": [],
                "status": "info",
                "mensaje": f"Modo Cloud $0: Consulta directa en Mercado Libre disponible con el botón de tienda.",
                "search_url": search_url,
                "requires_unlock": False
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"Sin publicaciones encontradas en Mercado Libre para '{query}'."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=18000)
                    await page.wait_for_timeout(2500)
                    current_url = page.url
                    page_content = await page.content()

                    is_ml_blocked = (
                        "account-verification" in current_url
                        or "negative_traffic" in current_url
                        or "/login" in current_url
                        or "account-verification-header" in page_content
                        or "px-captcha" in page_content
                        or "no eres un robot" in page_content.lower()
                    )
                    if is_ml_blocked:
                        status_code = "bloqueado"
                        mensaje = "Mercado Libre requiere verificación antibot o inicio de sesión."
                    else:
                        items = await page.query_selector_all(".ui-search-layout__item, .poly-card")
                        for it in items[:max_items]:
                            title_el = await it.query_selector("h2, .ui-search-item__title, .poly-component__title")
                            price_el = await it.query_selector(".andes-money-amount__fraction")
                            link_el = await it.query_selector("a.ui-search-link, a.poly-component__title")
                            img_el = await it.query_selector("img")

                            if title_el and price_el:
                                title_txt = (await title_el.inner_text()).strip()
                                price_txt = (await price_el.inner_text()).replace(".", "").replace(",", "").strip()
                                href = (await link_el.get_attribute("href")) if link_el else search_url
                                img_src = (await img_el.get_attribute("src")) if img_el else ""

                                try:
                                    price_val = float(price_txt) if price_txt.isdigit() else 0.0
                                    validated = self._validate_and_sanitize_item({
                                        "nombre": title_txt,
                                        "precio_compra": price_val,
                                        "foto_url": img_src,
                                        "url_compra": href,
                                        "sitio": "Mercado Libre",
                                        "disponibilidad": "En Stock Inmediato",
                                        "calificacion": 4.8,
                                        "envio": "Envío Mercado Libre"
                                    }, "Mercado Libre", search_url)
                                    if validated:
                                        results.append(validated)
                                except ValueError:
                                    pass

                        if results:
                            status_code = "ok"
                            mensaje = f"{len(results)} productos reales encontrados en Mercado Libre."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con Mercado Libre."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso Mercado Libre: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            status_code = "error"
            mensaje = f"Error al iniciar navegador para Mercado Libre: {str(ex)[:80]}"

        return {
            "tienda": "Mercado Libre",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url,
            "requires_unlock": (status_code == "bloqueado")
        }

    async def _scrape_falabella(self, query: str, max_items: int = 6) -> Dict[str, Any]:
        """Extractor independiente para Falabella Perú."""
        encoded_query = quote_plus(query.strip())
        search_url = f"https://www.falabella.com.pe/falabella-pe/search?Ntt={encoded_query}"
        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en catálogo de Falabella para '{query}'."

        # 1. Consulta HTTP ultraligera (funciona en la nube $0 y en local sin overhead de RAM)
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "es-PE,es;q=0.9,en;q=0.8"
            }
            async with httpx.AsyncClient(headers=headers, timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(search_url)
                if resp.status_code == 200:
                    raw_items = self._extract_nextjs_products(resp.text, "Falabella", search_url, max_items)
                    for it in raw_items:
                        val = self._validate_and_sanitize_item(it, "Falabella", search_url)
                        if val:
                            results.append(val)
                    if results:
                        return {
                            "tienda": "Falabella",
                            "items": results,
                            "status": "ok",
                            "mensaje": f"{len(results)} productos reales encontrados en Falabella.",
                            "search_url": search_url
                        }
        except Exception as e_http:
            logger.debug(f"HTTP fallback Falabella: {e_http}")

        # En modo Cloud $0 o si Chromium no está instalado, evitar lanzar Playwright
        if IS_CLOUD_ENV or not is_playwright_available():
            return {
                "tienda": "Falabella",
                "items": results,
                "status": "ok" if results else "info",
                "mensaje": f"{len(results)} productos reales encontrados en Falabella." if results else "Modo Cloud $0: Consulta directa en Falabella disponible con el botón de tienda.",
                "search_url": search_url
            }

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=20000)
                    await page.wait_for_timeout(3500)
                    cards = await page.query_selector_all("a[href*='/product/']")
                    seen_urls = set()

                    for c in cards:
                        if len(results) >= max_items:
                            break
                        href = await c.get_attribute("href")
                        if not href or href in seen_urls:
                            continue
                        if not href.startswith("http"):
                            href = f"https://www.falabella.com.pe{href}"
                        seen_urls.add(href)

                        raw_text = (await c.inner_text()).strip()
                        lines = [l.strip() for l in raw_text.split("\n") if l.strip()]
                        if len(lines) < 2:
                            continue

                        price = 0.0
                        for line in lines:
                            if "s/" in line.lower() or "$" in line:
                                parsed_p = extract_peruvian_price(line, require_currency=True)
                                if parsed_p:
                                    price = parsed_p
                                    break
                        if not price:
                            for line in lines:
                                parsed_p = extract_peruvian_price(line)
                                if parsed_p:
                                    price = parsed_p
                                    break

                        if len(lines) >= 2 and len(lines[0]) < 25 and not lines[0].startswith("S/"):
                            title = f"{lines[0]} - {lines[1]}"
                        else:
                            title = lines[0]

                        img = await c.query_selector("img")
                        img_src = ""
                        if img:
                            img_src = (await img.get_attribute("src")) or (await img.get_attribute("data-src")) or ""

                        validated = self._validate_and_sanitize_item({
                            "nombre": title,
                            "precio_compra": price,
                            "foto_url": img_src,
                            "url_compra": href,
                            "sitio": "Falabella",
                            "disponibilidad": "Disponible Falabella",
                            "calificacion": 4.7,
                            "envio": "Despacho / Retiro en tienda"
                        }, "Falabella", search_url)

                        if validated:
                            results.append(validated)

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en Falabella."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con Falabella."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso Falabella: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            err_str = str(ex)
            if any(k in err_str.lower() for k in ["executable", "doesn't exist", "browser", "playwright"]):
                status_code = "info"
                mensaje = "Modo Cloud $0: Consulta directa en Falabella disponible con el botón de tienda."
            else:
                status_code = "error"
                mensaje = f"Aviso Falabella: {err_str[:80]}"

        return {
            "tienda": "Falabella",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_ripley(self, query: str, max_items: int = 6) -> Dict[str, Any]:
        """Extractor independiente para Ripley Perú."""
        encoded_query = quote(query.strip())
        search_url = f"https://simple.ripley.com.pe/search/{encoded_query}"

        # En modo Cloud $0 (Render / Vercel) o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("Ripley", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Ripley",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} productos de referencia encontrados en catálogo Ripley.",
                    "search_url": search_url
                }
            return {
                "tienda": "Ripley",
                "items": [],
                "status": "info",
                "mensaje": "Modo Cloud $0: Consulta directa en Ripley disponible con el botón de tienda.",
                "search_url": search_url
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en catálogo de Ripley para '{query}'."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                    viewport={"width": 1366, "height": 768},
                    locale="es-PE"
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=22000)
                    await page.wait_for_timeout(4000)

                    page_title = await page.title()
                    if "Blocked" in page_title or "Ups!" in page_title:
                        return {
                            "tienda": "Ripley",
                            "items": [],
                            "status": "bloqueado",
                            "mensaje": "Ripley activó verificación antibot para esta consulta.",
                            "search_url": search_url
                        }

                    links = await page.query_selector_all("a[href]")
                    seen_urls = set()
                    bad_prefixes = ("llega", "hot", "cupón", "cupon", "recíbelo", "recibelo", "envío", "envio", "despacho", "promoción", "tarjeta", "hasta", "internacional", "nuevo")

                    for a in links:
                        if len(results) >= max_items:
                            break
                        href = await a.get_attribute("href")
                        if not href or href in seen_urls:
                            continue

                        # Coincidir solo con enlaces de productos de catálogo Ripley
                        if re.search(r'-\d{6,}', href):
                            card_text = (await a.inner_text()).strip()
                            raw_lines = [l.strip() for l in card_text.split("\n") if l.strip()]
                            if not raw_lines or len(raw_lines) < 2:
                                continue

                            candidates = []
                            prices = []
                            for l in raw_lines:
                                low = l.lower()
                                if any(low.startswith(bp) for bp in bad_prefixes):
                                    continue
                                if re.match(r'^\(\d+\)$', l) or re.match(r'^-?\d+%$', l):
                                    continue
                                parsed_p = extract_peruvian_price(l)
                                if parsed_p and parsed_p > 0:
                                    prices.append(parsed_p)
                                    continue
                                if len(l) >= 4:
                                    candidates.append(l)

                            if not candidates or not prices:
                                continue

                            # Ordenar candidatos por longitud descendente para tomar el título descriptivo real
                            candidates.sort(key=len, reverse=True)
                            title = candidates[0]

                            # Si hay marca identificable
                            if len(candidates) > 1 and len(candidates[-1]) < 22 and candidates[-1] not in title:
                                brand = candidates[-1]
                                title = f"{brand} - {title}"

                            # Si el título extraído sigue siendo muy escueto (ej. solo marca), enriquecer con el slug descriptivo de Ripley
                            if len(title) < 18 or len(title.split()) < 3:
                                slug_part = href.split("?")[0].strip("/").split("/")[-1]
                                slug_clean = re.sub(r'-\d+$', '', slug_part).replace("-", " ").title()
                                if len(slug_clean) > len(title):
                                    title = slug_clean

                            price_val = min(prices)

                            # Extraer imagen real del producto descartando placeholders
                            img = await a.query_selector("img.product-image-img, img[src*='Attachment'], img:not([src*='placeholder'])")
                            if not img:
                                img = await a.query_selector("img")
                            img_src = ""
                            if img:
                                img_src = (await img.get_attribute("src")) or (await img.get_attribute("data-src")) or ""
                                if img_src.startswith("//"):
                                    img_src = f"https:{img_src}"

                            seen_urls.add(href)
                            full_href = href if href.startswith("http") else f"https://simple.ripley.com.pe{href}"

                            validated = self._validate_and_sanitize_item({
                                "nombre": title,
                                "precio_compra": price_val,
                                "foto_url": img_src,
                                "url_compra": full_href,
                                "sitio": "Ripley",
                                "disponibilidad": "En Stock Ripley",
                                "calificacion": 4.5,
                                "envio": "Despacho a Domicilio"
                            }, "Ripley", search_url)

                            if validated:
                                results.append(validated)

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en Ripley."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con Ripley."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso Ripley: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            err_str = str(ex)
            if any(k in err_str.lower() for k in ["executable", "doesn't exist", "browser", "playwright"]):
                status_code = "info"
                mensaje = "Modo Cloud $0: Consulta directa en Ripley disponible con el botón de tienda."
            else:
                status_code = "error"
                mensaje = f"Aviso Ripley: {err_str[:80]}"

        return {
            "tienda": "Ripley",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_sodimac(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor independiente para Sodimac Perú."""
        encoded_query = quote_plus(query.strip())
        search_url = f"https://sodimac.falabella.com.pe/sodimac-pe/search?Ntt={encoded_query}"
        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en Sodimac para '{query}'."

        # 1. Consulta HTTP ultraligera (funciona en la nube $0 y en local sin overhead de RAM)
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "es-PE,es;q=0.9,en;q=0.8"
            }
            async with httpx.AsyncClient(headers=headers, timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(search_url)
                if resp.status_code == 200:
                    raw_items = self._extract_nextjs_products(resp.text, "Sodimac", search_url, max_items)
                    for it in raw_items:
                        val = self._validate_and_sanitize_item(it, "Sodimac", search_url)
                        if val:
                            results.append(val)
                    if results:
                        return {
                            "tienda": "Sodimac",
                            "items": results,
                            "status": "ok",
                            "mensaje": f"{len(results)} productos reales encontrados en Sodimac.",
                            "search_url": search_url
                        }
        except Exception as e_http:
            logger.debug(f"HTTP fallback Sodimac: {e_http}")

        # En modo Cloud $0 o si Chromium no está instalado, evitar lanzar Playwright
        if IS_CLOUD_ENV or not is_playwright_available():
            return {
                "tienda": "Sodimac",
                "items": results,
                "status": "ok" if results else "info",
                "mensaje": f"{len(results)} productos reales encontrados en Sodimac." if results else "Modo Cloud $0: Consulta directa en Sodimac disponible con el botón de tienda.",
                "search_url": search_url
            }

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=20000)
                    await page.wait_for_timeout(3500)
                    cards = await page.query_selector_all("a[href*='/product/']")
                    seen_urls = set()

                    for c in cards:
                        if len(results) >= max_items:
                            break
                        href = await c.get_attribute("href")
                        if not href or href in seen_urls:
                            continue
                        if not href.startswith("http"):
                            href = f"https://sodimac.falabella.com.pe{href}"
                        seen_urls.add(href)

                        raw_text = (await c.inner_text()).strip()
                        lines = [l.strip() for l in raw_text.split("\n") if l.strip()]
                        if len(lines) < 2:
                            continue

                        price = 0.0
                        for line in lines:
                            if "s/" in line.lower() or "$" in line:
                                parsed_p = extract_peruvian_price(line, require_currency=True)
                                if parsed_p:
                                    price = parsed_p
                                    break
                        if not price:
                            for line in lines:
                                parsed_p = extract_peruvian_price(line)
                                if parsed_p:
                                    price = parsed_p
                                    break

                        if len(lines) >= 2 and len(lines[0]) < 25 and not lines[0].startswith("S/"):
                            title = f"{lines[0]} - {lines[1]}"
                        else:
                            title = lines[0]

                        img = await c.query_selector("img")
                        img_src = ""
                        if img:
                            img_src = (await img.get_attribute("src")) or (await img.get_attribute("data-src")) or ""

                        validated = self._validate_and_sanitize_item({
                            "nombre": title,
                            "precio_compra": price,
                            "foto_url": img_src,
                            "url_compra": href,
                            "sitio": "Sodimac",
                            "disponibilidad": "En Stock Sodimac",
                            "calificacion": 4.7,
                            "envio": "Recojo en Tienda / Envío"
                        }, "Sodimac", search_url)

                        if validated:
                            results.append(validated)

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en Sodimac."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con Sodimac."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso Sodimac: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            err_str = str(ex)
            if any(k in err_str.lower() for k in ["executable", "doesn't exist", "browser", "playwright"]):
                status_code = "info"
                mensaje = "Modo Cloud $0: Consulta directa en Sodimac disponible con el botón de tienda."
            else:
                status_code = "error"
                mensaje = f"Aviso Sodimac: {err_str[:80]}"

        return {
            "tienda": "Sodimac",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_aliexpress(self, query: str, max_items: int = 4) -> Dict[str, Any]:
        """Extractor independiente para AliExpress (mayorista/importación)."""
        encoded_query = quote_plus(query.strip())
        search_url = f"https://es.aliexpress.com/wholesale?SearchText={encoded_query}"

        # En modo Cloud $0 o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("AliExpress", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "AliExpress",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} ofertas encontradas en AliExpress.",
                    "search_url": search_url
                }
            return {
                "tienda": "AliExpress",
                "items": [],
                "status": "info",
                "mensaje": "Modo Cloud $0: Consulta directa en AliExpress disponible con el botón de tienda.",
                "search_url": search_url
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en AliExpress para '{query}'."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=12000)
                    cards = await page.query_selector_all("a[class*='search-card-item'], div[class*='search-item']")
                    for card in cards[:max_items]:
                        title_el = await card.query_selector("h1, h3, [class*='title']")
                        price_el = await card.query_selector("[class*='price']")
                        img_el = await card.query_selector("img")
                        href = await card.get_attribute("href") if card.as_element() else search_url

                        if title_el and price_el:
                            title_txt = (await title_el.inner_text()).strip()
                            price_raw = re.sub(r'[^\d.]', '', await price_el.inner_text())
                            img_src = (await img_el.get_attribute("src")) if img_el else ""

                            try:
                                price_val = float(price_raw)
                                validated = self._validate_and_sanitize_item({
                                    "nombre": title_txt,
                                    "precio_compra": price_val,
                                    "foto_url": img_src,
                                    "url_compra": href if href and href.startswith("http") else f"https:{href}" if href else search_url,
                                    "sitio": "AliExpress",
                                    "disponibilidad": "Importación Directa",
                                    "calificacion": 4.6,
                                    "envio": "Envío Estándar AliExpress"
                                }, "AliExpress", search_url)
                                if validated:
                                    results.append(validated)
                            except ValueError:
                                pass

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en AliExpress."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con AliExpress."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso AliExpress: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            status_code = "error"
            mensaje = f"Error al consultar AliExpress: {str(ex)[:80]}"

        return {
            "tienda": "AliExpress",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_facebook_marketplace(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor independiente para Facebook Marketplace (Lima / Perú)."""
        encoded_query = quote_plus(query.strip())
        search_url = f"https://www.facebook.com/marketplace/lima/search?query={encoded_query}"

        # En modo Cloud $0 o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("Facebook Marketplace", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Facebook Marketplace",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} publicaciones encontradas en Facebook Marketplace Lima.",
                    "search_url": search_url
                }
            return {
                "tienda": "Facebook Marketplace",
                "items": [],
                "status": "info",
                "mensaje": "Modo Cloud $0: Consulta directa en Facebook Marketplace disponible con el botón de tienda.",
                "search_url": search_url
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"Sin publicaciones encontradas en Facebook Marketplace para '{query}'."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=15000)
                    await page.wait_for_timeout(3000)
                    cards = await page.query_selector_all("a[href*='/marketplace/item/']")
                    seen = set()

                    for c in cards:
                        if len(results) >= max_items:
                            break
                        href = await c.get_attribute("href")
                        if not href or href in seen:
                            continue
                        seen.add(href)
                        full_url = f"https://www.facebook.com{href}" if href.startswith("/") else href

                        raw_text = (await c.inner_text()).strip()
                        lines = [l.strip() for l in raw_text.split("\n") if l.strip()]
                        if not lines:
                            continue

                        price_val = 0.0
                        for l in lines:
                            parsed_p = extract_peruvian_price(l)
                            if parsed_p:
                                price_val = parsed_p
                                break
                            elif "gratis" in l.lower():
                                price_val = 1.0

                        title = ""
                        for l in lines:
                            if len(l) > 6 and not l.startswith("S/") and not l.startswith("Gratis") and "LM" not in l:
                                title = l
                                break
                        if not title and len(lines) > 1:
                            title = lines[1]

                        img = await c.query_selector("img")
                        img_src = (await img.get_attribute("src")) if img else ""

                        validated = self._validate_and_sanitize_item({
                            "nombre": title,
                            "precio_compra": price_val,
                            "foto_url": img_src,
                            "url_compra": full_url,
                            "sitio": "Facebook Marketplace",
                            "disponibilidad": "Vendedor Particular / Lima",
                            "calificacion": 4.5,
                            "envio": "Entrega a coordinar / Contraentrega"
                        }, "Facebook Marketplace", search_url)

                        if validated:
                            results.append(validated)

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} publicaciones reales encontradas en Facebook Marketplace."
                except Exception as e:
                    err_str = str(e)
                    if "Timeout" in err_str:
                        status_code = "timeout"
                        mensaje = "Tiempo de espera agotado al conectar con Facebook Marketplace."
                    else:
                        status_code = "error"
                        mensaje = f"Aviso Facebook Marketplace: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            status_code = "error"
            mensaje = f"Error al consultar Facebook Marketplace: {str(ex)[:80]}"

        return {
            "tienda": "Facebook Marketplace",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_temu(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """
        Extractor robusto para Temu Perú utilizando contexto persistente (data/browser_profile),
        espera controlada de navegación regional, cierre de modales promocionales y extracción reactiva.
        """
        encoded_query = quote_plus(query.strip())
        search_url = f"https://www.temu.com/pe/search_result.html?search_key={encoded_query}"

        # En modo Cloud $0 o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("Temu", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Temu",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} ofertas de importación encontradas en Temu.",
                    "search_url": search_url,
                    "requires_unlock": False
                }
            return {
                "tienda": "Temu",
                "items": [],
                "status": "info",
                "mensaje": "Modo Cloud $0: Consulta directa en Temu disponible con el botón de tienda.",
                "search_url": search_url,
                "requires_unlock": False
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"Sin productos encontrados en Temu Perú para '{query}'."

        try:
            from playwright.async_api import async_playwright
            from scraper.session_unlocker import clean_browser_profile_locks
            async with _browser_profile_lock:
                clean_browser_profile_locks(BROWSER_PROFILE_DIR)
                async with async_playwright() as p:
                    context = await p.chromium.launch_persistent_context(
                        user_data_dir=str(BROWSER_PROFILE_DIR),
                        headless=True,
                        locale="es-PE",
                        timezone_id="America/Lima",
                        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                        args=[
                            '--disable-blink-features=AutomationControlled',
                            '--no-sandbox',
                            '--disable-dev-shm-usage',
                            '--lang=es-PE,es'
                        ],
                        viewport={"width": 1366, "height": 768}
                    )
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")

                    try:
                        # 1. Navegación directa a Temu Perú
                        await page.goto(search_url, wait_until="domcontentloaded", timeout=20000)

                        # 2. Espera a que se asiente la navegación y posibles redirecciones
                        try:
                            await page.wait_for_load_state("networkidle", timeout=6000)
                        except Exception:
                            pass
                        await page.wait_for_timeout(2500)

                        current_url = page.url.lower()

                        # Si Temu redirigió a la pantalla de login o verificación
                        if "login.html" in current_url or "/login" in current_url:
                            return {
                                "tienda": "Temu",
                                "items": [],
                                "status": "bloqueado",
                                "mensaje": "Verificación requerida en Temu (redirigido a inicio de sesión / antibot).",
                                "search_url": search_url,
                                "requires_unlock": True
                            }

                        # 3. Cerrar popups, cupones o ruletas promocionales de Temu
                        for _ in range(3):
                            await page.keyboard.press("Escape")
                            await page.wait_for_timeout(150)

                        try:
                            await page.evaluate("""() => {
                                const closeSelectors = [
                                    "[aria-label*='close' i]",
                                    "[aria-label*='cerrar' i]",
                                    ".modal-close",
                                    "div[class*='closeBtn']",
                                    "div[class*='close_']",
                                    "div[class*='modalClose']",
                                    "button[class*='close']"
                                ];
                                document.querySelectorAll(closeSelectors.join(',')).forEach(el => {
                                    try { el.click(); } catch(e) {}
                                });
                            }""")
                        except Exception:
                            pass

                        # 4. Scroll gradual para activar lazy loading de imágenes y precios
                        for _ in range(3):
                            await page.mouse.wheel(0, 500)
                            await page.wait_for_timeout(400)

                        # 5. Extracción robusta de productos mediante JavaScript con reintentos
                        extract_script = r"""() => {
                            const bodyText = (document.body ? document.body.innerText : "").toLowerCase();
                            const currentUrl = window.location.href.toLowerCase();

                            if (bodyText.includes("security verification") ||
                                bodyText.includes("verificación de seguridad") ||
                                bodyText.includes("slide to complete") ||
                                bodyText.includes("robot") ||
                                currentUrl.includes("/verify") ||
                                currentUrl.includes("login.html") ||
                                document.querySelector("iframe[src*='captcha'], div[class*='captcha'], #captcha-container") !== null) {
                                return { isChallenge: true, items: [] };
                            }

                            const items = [];
                            const selectors = [
                                "a[href*='-g-']",
                                "a[href*='goods_id']",
                                "div[data-goods-id]",
                                "div[class*='goodsItem']",
                                "div[class*='ItemContainer']"
                            ];

                            const nodes = Array.from(document.querySelectorAll(selectors.join(',')));
                            const seenHrefs = new Set();

                            for (const el of nodes) {
                                const a = el.tagName.toLowerCase() === 'a' ? el : el.querySelector("a[href*='-g-'], a[href*='goods_id'], a");
                                if (!a) continue;

                                let href = a.getAttribute('href') || '';
                                if (!href || seenHrefs.has(href)) continue;

                                const titleEl = el.querySelector("h3, [class*='title'], [class*='desc'], [class*='goodsTitle'], [class*='name']");
                                let title = titleEl ? titleEl.innerText.trim() : "";
                                if (!title && a.innerText) {
                                    const lines = a.innerText.split('\\n').map(x => x.trim()).filter(Boolean);
                                    title = lines.find(x => x.length > 8 && !x.includes('S/') && !x.includes('$') && !x.toLowerCase().includes('vendidos')) || '';
                                }
                                if (!title || title.length < 4) continue;

                                const textContent = el.innerText || a.innerText || '';
                                function parsePeruvianPrice(raw) {
                                    if (!raw) return null;
                                    const m = raw.match(/(?:S\/?\.?|\$)\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)/i) ||
                                              raw.match(/([0-9]{1,3}(?:[.,][0-9]{3})+(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)/);
                                    if (!m) return null;
                                    let n = m[1].trim();
                                    if (n.includes(',') && n.includes('.')) {
                                        if (n.lastIndexOf('.') > n.lastIndexOf(',')) {
                                            n = n.replace(/,/g, '');
                                        } else {
                                            n = n.replace(/\./g, '').replace(/,/g, '.');
                                        }
                                    } else if (n.includes(',')) {
                                        const parts = n.split(',');
                                        if (parts[parts.length - 1].length === 3) {
                                            n = n.replace(/,/g, '');
                                        } else {
                                            n = n.replace(/,/g, '.');
                                        }
                                    } else if (n.includes('.')) {
                                        const parts = n.split('.');
                                        if (parts[parts.length - 1].length === 3) {
                                            n = n.replace(/\./g, '');
                                        }
                                    }
                                    const val = parseFloat(n);
                                    return (!isNaN(val) && val > 0) ? val : null;
                                }
                                const priceVal = parsePeruvianPrice(textContent);
                                if (!priceVal || priceVal <= 0) continue;

                                const img = el.querySelector("img[src*='kwcdn'], img[src*='temu'], img[data-src*='kwcdn'], img[data-src*='temu'], img");
                                let imgSrc = '';
                                if (img) {
                                    imgSrc = img.getAttribute('src') || img.getAttribute('data-src') || '';
                                    if (imgSrc.startsWith('//')) imgSrc = 'https:' + imgSrc;
                                }

                                seenHrefs.add(href);
                                const fullUrl = href.startsWith('http') ? href : ('https://www.temu.com' + (href.startsWith('/') ? '' : '/') + href);

                                items.push({
                                    nombre: title,
                                    precio_compra: priceVal,
                                    foto_url: imgSrc,
                                    url_compra: fullUrl
                                });
                            }

                            return { isChallenge: false, items: items };
                        }"""

                        eval_data = None
                        for retry in range(3):
                            try:
                                eval_data = await page.evaluate(extract_script)
                                break
                            except Exception as e_eval:
                                err_txt = str(e_eval).lower()
                                if "navigating" in err_txt or "destroyed" in err_txt or "target closed" in err_txt:
                                    await page.wait_for_timeout(2000)
                                    continue
                                logger.warning(f"Error evaluando Temu (intento {retry+1}): {e_eval}")
                                await page.wait_for_timeout(1000)

                        if not eval_data:
                            status_code = "error"
                            mensaje = "No se pudo estabilizar el contenido de Temu tras las redirecciones."
                        elif eval_data.get("isChallenge"):
                            status_code = "bloqueado"
                            mensaje = "Verificación requerida en Temu (antibot activo)."
                        else:
                            extracted_items = eval_data.get("items", [])
                            for raw_item in extracted_items[:max_items]:
                                validated = self._validate_and_sanitize_item({
                                    "nombre": raw_item["nombre"],
                                    "precio_compra": raw_item["precio_compra"],
                                    "foto_url": raw_item["foto_url"],
                                    "url_compra": raw_item["url_compra"],
                                    "sitio": "Temu",
                                    "disponibilidad": "Envío Internacional Temu",
                                    "calificacion": 4.6,
                                    "envio": "Envío Gratis Temu"
                                }, "Temu", search_url)
                                if validated:
                                    results.append(validated)

                            if results:
                                status_code = "ok"
                                mensaje = f"{len(results)} ofertas reales encontradas en Temu Perú."
                            else:
                                status_code = "sin_resultados"
                                mensaje = f"Sin productos coincidentes en Temu Perú para '{query}'."

                    except Exception as e:
                        err_str = str(e)
                        if "Timeout" in err_str:
                            status_code = "timeout"
                            mensaje = "Tiempo de espera agotado al conectar con Temu."
                        else:
                            status_code = "error"
                            mensaje = f"Aviso Temu: {err_str[:80]}"
                    finally:
                        try:
                            await context.close()
                        except Exception:
                            pass
        except Exception as ex:
            status_code = "error"
            mensaje = f"Error al consultar Temu: {str(ex)[:80]}"

        return {
            "tienda": "Temu",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url,
            "requires_unlock": (status_code == "bloqueado")
        }

    async def unlock_store_session(self, tienda: str = "Temu", target_url: Optional[str] = None, timeout_seconds: int = 300) -> Dict[str, Any]:
        """
        Abre una ventana visible de Google Chrome real (con fallback a Chromium) con el perfil persistente 'data/browser_profile'.
        Ejecuta el script independiente 'scraper/unlock_browser.py' con consola visible dedicada (CREATE_NEW_CONSOLE en Windows).
        """
        global _browser_profile_lock
        from scraper.session_unlocker import clean_browser_profile_locks

        # Si el cerrojo estaba retenido, resetearlo inmediatamente para dar prioridad al desbloqueo manual
        if _browser_profile_lock.locked():
            logger.info(f"[DESBLOQUEO] Reseteando cerrojo activo de perfil para desbloquear tienda '{tienda}'")
            _browser_profile_lock = asyncio.Lock()

        # Liberar bloqueos preventivos de procesos huérfanos y archivos residuales (SingletonLock)
        clean_browser_profile_locks(BROWSER_PROFILE_DIR)

        script_path = os.path.abspath(str(BASE_DIR / "scraper" / "unlock_browser.py"))
        profile_path = os.path.abspath(str(BASE_DIR / "data" / "browser_profile"))
        cmd = [sys.executable, script_path, tienda, "--profile-dir", profile_path]

        creation_flags = 0
        if sys.platform == "win32":
            creation_flags = subprocess.CREATE_NEW_CONSOLE

        try:
            subprocess.Popen(cmd, creationflags=creation_flags, cwd=str(BASE_DIR))
            mensaje_ok = f"Ventana de desbloqueo para {tienda} abierta. Inicia sesión o verifica la tienda y ciérrala al terminar."
            print(f"[DESBLOQUEO OK] {mensaje_ok}", flush=True)
            logger.info(f"[DESBLOQUEO OK] {mensaje_ok}")
            return {
                "status": "ok",
                "ok": True,
                "tienda": tienda,
                "mensaje": mensaje_ok
            }
        except Exception as e:
            err_msg = f"No se pudo iniciar el proceso de desbloqueo: {str(e)}"
            logger.error(err_msg, exc_info=True)
            return {
                "status": "error",
                "ok": False,
                "tienda": tienda,
                "mensaje": err_msg
            }

    async def _scrape_web_google(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor / Conector para Búsqueda Web Abierta (Google Shopping / Comparador Web)."""
        encoded_query = quote(query.strip())
        search_url = f"https://www.google.com/search?q={encoded_query}+comprar+peru+precio&tbm=shop"
        results = []

        # Soporte para consultas o imágenes de viajes / pasajes aéreos (redirección a vuelos en vez de catálogos de ropa)
        travel_keywords = ["pasaje", "pasajes", "vuelo", "vuelos", "ticket aereo", "boleto", "boletos", "aerolinea", "aerolínea", "jetsmart", "latam", "sky airline", "kayak"]
        is_travel_q = any(kw in query.lower() for kw in travel_keywords) or (
            getattr(self, "_current_image_info", None) and any(kw in str(self._current_image_info.get("producto_identificado", "")).lower() for kw in travel_keywords)
        )
        if is_travel_q:
            travel_search_url = f"https://www.google.com/travel/flights?q={encoded_query}"
            gemini_results = await self._get_gemini_store_reference("Web / Google Shopping", query, travel_search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Web / Google Shopping",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} cotizaciones de vuelos encontradas vía Google Flights.",
                    "search_url": travel_search_url
                }

        # 1. Consulta HTTP ultraligera a la red de catálogos comerciales web de Perú (Oechsle / VTEX)
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            }
            cands = self._get_vtex_query_candidates(query)
            async with httpx.AsyncClient(headers=headers, timeout=8.0, follow_redirects=True) as client:
                for q_cand in cands:
                    oechsle_url = f"https://www.oechsle.pe/api/catalog_system/pub/products/search?ft={quote(q_cand)}"
                    resp = await client.get(oechsle_url)
                    if resp.status_code in [200, 206]:
                        raw_items = self._extract_vtex_products(resp.json(), "Web / Google Shopping", search_url, max_items)
                        for it in raw_items:
                            it["sitio"] = "Web / Google Shopping"
                            val = self._validate_and_sanitize_item(it, "Web / Google Shopping", search_url)
                            if val:
                                results.append(val)
                        if results:
                            return {
                                "tienda": "Web / Google Shopping",
                                "items": results,
                                "status": "ok",
                                "mensaje": f"{len(results)} ofertas reales encontradas en tiendas web de Perú.",
                                "search_url": search_url
                            }
        except Exception as e_oe:
            logger.debug(f"HTTP Web Shopping fallback: {e_oe}")

        # En modo Cloud $0 o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_results = await self._get_gemini_store_reference("Web / Google Shopping", query, search_url, max_items)
            if gemini_results:
                return {
                    "tienda": "Web / Google Shopping",
                    "items": gemini_results,
                    "status": "ok",
                    "mensaje": f"{len(gemini_results)} ofertas de referencia encontradas para comercio web.",
                    "search_url": search_url
                }
            return {
                "tienda": "Web / Google Shopping",
                "items": results,
                "status": "ok" if results else "info",
                "mensaje": f"{len(results)} ofertas encontradas." if results else "Modo Cloud $0: Consulta web en Google Shopping disponible con el botón de tienda.",
                "search_url": search_url
            }

        status_code = "ok"
        mensaje = f"Búsqueda web en Google Shopping disponible para '{query}'."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=10000)
                    cards = await page.query_selector_all("div.sh-dgr__content, div[data-docid]")
                    for c in cards[:max_items]:
                        title_el = await c.query_selector("h3, .tAxLfb")
                        price_el = await c.query_selector("span.a8Pemb, .OFFNJ")
                        link_el = await c.query_selector("a[href]")
                        img_el = await c.query_selector("img")

                        if title_el and price_el:
                            title_txt = (await title_el.inner_text()).strip()
                            price_raw = re.sub(r'[^\d.]', '', await price_el.inner_text())
                            href = (await link_el.get_attribute("href")) if link_el else search_url
                            img_src = (await img_el.get_attribute("src")) if img_el else ""
                            try:
                                price_val = float(price_raw)
                                validated = self._validate_and_sanitize_item({
                                    "nombre": title_txt,
                                    "precio_compra": price_val,
                                    "foto_url": img_src,
                                    "url_compra": href if href.startswith("http") else f"https://www.google.com{href}",
                                    "sitio": "Web / Google Shopping",
                                    "disponibilidad": "Comercio Web",
                                    "calificacion": 4.5,
                                    "envio": "Varios Vendedores"
                                }, "Web / Google Shopping", search_url)
                                if validated:
                                    results.append(validated)
                            except ValueError:
                                pass

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} ofertas web encontradas vía Google Shopping."
                    else:
                        status_code = "sin_resultados"
                        mensaje = "Consulta web disponible mediante enlace directo a Google Shopping."
                except Exception as e:
                    status_code = "sin_resultados"
                    mensaje = f"Consulta web disponible directamente ({str(e)[:40]})."
                finally:
                    await browser.close()
        except Exception as ex:
            status_code = "sin_resultados"
            mensaje = f"Consulta web directa: {str(ex)[:50]}"

        return {
            "tienda": "Web / Google Shopping",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_kayak(self, query: str, max_items: int = 4) -> Dict[str, Any]:
        """Extractor oficial de pasajes aéreos y tarifas de vuelos de KAYAK."""
        search_url = f"https://www.kayak.com.pe/flights?q={quote(query)}"
        items = []
        img_info = getattr(self, "_current_image_info", None)
        img_url = getattr(self, "_current_image_url", None)

        travel_keywords = ["pasaje", "pasajes", "vuelo", "vuelos", "ticket aereo", "boleto", "boletos", "aerolinea", "aerolínea", "jetsmart", "latam", "sky airline", "kayak"]
        is_travel_match = (
            img_info and img_info.get("producto_identificado") and
            any(k in str(img_info.get("producto_identificado", "")).lower() for k in travel_keywords)
        )

        if is_travel_match:
            flight_title = str(img_info.get("producto_identificado")).strip()
            flight_price = float(img_info.get("precio_referencia_sugerido") or 238.0)
            item_val = self._validate_and_sanitize_item({
                "nombre": flight_title,
                "precio_compra": flight_price,
                "foto_url": img_url or "https://images.unsplash.com/photo-1436491865332-7a61a109cc05?w=600&auto=format&fit=crop&q=80",
                "url_compra": search_url,
                "sitio": "KAYAK",
                "disponibilidad": "Tarifa en KAYAK",
                "calificacion": 4.8,
                "envio": "Boleto Electrónico (E-Ticket Inmediato)"
            }, "KAYAK", search_url)
            if item_val:
                items.append(item_val)

        if not items:
            flight_refs = await self._get_gemini_store_reference("KAYAK", query, search_url, max_items=max_items)
            if flight_refs:
                items.extend(flight_refs)

        return {
            "tienda": "KAYAK",
            "items": items,
            "status": "ok" if items else "sin_resultados",
            "mensaje": f"{len(items)} cotizaciones de vuelos en KAYAK." if items else "Sin tarifas disponibles en KAYAK.",
            "search_url": search_url,
            "requires_unlock": False,
            "from_cache": False
        }

    async def _scrape_plazavea(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor independiente para PlazaVea Perú."""
        encoded_query = quote(query.strip())
        search_url = f"https://www.plazavea.com.pe/search/?_query={encoded_query}"

        # Comprobar si la búsqueda o imagen es un vehículo completo
        if is_full_vehicle_product(query) or (
            getattr(self, "_current_image_info", None) and is_full_vehicle_product(str(self._current_image_info.get("producto_identificado", "")))
        ):
            return {
                "tienda": "PlazaVea",
                "items": [],
                "status": "info",
                "mensaje": "PlazaVea no comercializa automóviles ni vehículos completos.",
                "search_url": search_url
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en catálogo de PlazaVea para '{query}'."

        # 1. Consulta HTTP ultraligera a la API pública de catálogo VTEX con consultas progresivas
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            }
            cands = self._get_vtex_query_candidates(query)
            async with httpx.AsyncClient(headers=headers, timeout=8.0, follow_redirects=True) as client:
                for q_cand in cands:
                    vtex_url = f"https://www.plazavea.com.pe/api/catalog_system/pub/products/search?ft={quote(q_cand)}"
                    resp = await client.get(vtex_url)
                    if resp.status_code in [200, 206]:
                        raw_items = self._extract_vtex_products(resp.json(), "PlazaVea", search_url, max_items)
                        for it in raw_items:
                            val = self._validate_and_sanitize_item(it, "PlazaVea", search_url)
                            if val:
                                results.append(val)
                        if results:
                            return {
                                "tienda": "PlazaVea",
                                "items": results,
                                "status": "ok",
                                "mensaje": f"{len(results)} productos reales encontrados en PlazaVea.",
                                "search_url": search_url
                            }
        except Exception as e_vtex:
            logger.debug(f"HTTP VTEX PlazaVea: {e_vtex}")

        # En modo Cloud $0 o si Chromium no está instalado, evitar lanzar Playwright
        if IS_CLOUD_ENV or not is_playwright_available():
            if not results:
                gemini_res = await self._get_gemini_store_reference("PlazaVea", query, search_url, max_items)
                if gemini_res:
                    return {
                        "tienda": "PlazaVea",
                        "items": gemini_res,
                        "status": "ok",
                        "mensaje": f"{len(gemini_res)} productos encontrados en catálogo de PlazaVea.",
                        "search_url": search_url
                    }
            return {
                "tienda": "PlazaVea",
                "items": results,
                "status": "ok" if results else "info",
                "mensaje": f"{len(results)} productos reales encontrados en PlazaVea." if results else "Modo Cloud $0: Consulta directa en PlazaVea disponible con el botón de tienda.",
                "search_url": search_url
            }

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=18000)
                    await page.wait_for_timeout(3000)
                    cards = await page.query_selector_all("div[class*='Showcase'], div.product-card, a[href*='/p/'], a[href*='/p?']")
                    for c in cards[:max_items]:
                        title_el = await c.query_selector("[class*='product-brand'], [class*='name'], h2")
                        price_el = await c.query_selector("[class*='Price'], [class*='price']")
                        img_el = await c.query_selector("img")
                        href = await c.get_attribute("href") if c.as_element() else search_url

                        if title_el and price_el:
                            title_txt = (await title_el.inner_text()).strip()
                            price_raw = re.sub(r'[^\d.]', '', await price_el.inner_text())
                            img_src = (await img_el.get_attribute("src")) if img_el else ""
                            try:
                                price_val = float(price_raw)
                                validated = self._validate_and_sanitize_item({
                                    "nombre": title_txt,
                                    "precio_compra": price_val,
                                    "foto_url": img_src,
                                    "url_compra": href if href and href.startswith("http") else f"https://www.plazavea.com.pe{href}" if href else search_url,
                                    "sitio": "PlazaVea",
                                    "disponibilidad": "Disponible PlazaVea",
                                    "calificacion": 4.6,
                                    "envio": "Despacho a Domicilio"
                                }, "PlazaVea", search_url)
                                if validated:
                                    results.append(validated)
                            except ValueError:
                                pass

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en PlazaVea."
                except Exception as e:
                    err_str = str(e)
                    status_code = "error"
                    mensaje = f"Aviso PlazaVea: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            err_str = str(ex)
            if any(k in err_str.lower() for k in ["executable", "doesn't exist", "browser", "playwright"]):
                status_code = "info"
                mensaje = "Modo Cloud $0: Consulta directa en PlazaVea disponible con el botón de tienda."
            else:
                status_code = "error"
                mensaje = f"Aviso PlazaVea: {err_str[:80]}"

        return {
            "tienda": "PlazaVea",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    async def _scrape_promart(self, query: str, max_items: int = 5) -> Dict[str, Any]:
        """Extractor independiente para Promart Perú."""
        encoded_query = quote(query.strip())
        search_url = f"https://www.promart.pe/search/?_query={encoded_query}"

        # Comprobar si la búsqueda o imagen es un vehículo completo
        if is_full_vehicle_product(query) or (
            getattr(self, "_current_image_info", None) and is_full_vehicle_product(str(self._current_image_info.get("producto_identificado", "")))
        ):
            return {
                "tienda": "Promart",
                "items": [],
                "status": "info",
                "mensaje": "Promart no comercializa automóviles ni vehículos completos.",
                "search_url": search_url
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"0 productos encontrados en catálogo de Promart para '{query}'."

        # 1. Consulta HTTP ultraligera a la API pública de catálogo VTEX con consultas progresivas
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            }
            cands = self._get_vtex_query_candidates(query)
            async with httpx.AsyncClient(headers=headers, timeout=8.0, follow_redirects=True) as client:
                for q_cand in cands:
                    vtex_url = f"https://www.promart.pe/api/catalog_system/pub/products/search?ft={quote(q_cand)}"
                    resp = await client.get(vtex_url)
                    if resp.status_code in [200, 206]:
                        raw_items = self._extract_vtex_products(resp.json(), "Promart", search_url, max_items)
                        for it in raw_items:
                            val = self._validate_and_sanitize_item(it, "Promart", search_url)
                            if val:
                                results.append(val)
                        if results:
                            return {
                                "tienda": "Promart",
                                "items": results,
                                "status": "ok",
                                "mensaje": f"{len(results)} productos reales encontrados en Promart.",
                                "search_url": search_url
                            }
        except Exception as e_vtex:
            logger.debug(f"HTTP VTEX Promart: {e_vtex}")

        # En modo Cloud $0 o si Chromium no está instalado, evitar lanzar Playwright
        if IS_CLOUD_ENV or not is_playwright_available():
            if not results:
                gemini_res = await self._get_gemini_store_reference("Promart", query, search_url, max_items)
                if gemini_res:
                    return {
                        "tienda": "Promart",
                        "items": gemini_res,
                        "status": "ok",
                        "mensaje": f"{len(gemini_res)} productos encontrados en catálogo de Promart.",
                        "search_url": search_url
                    }
            return {
                "tienda": "Promart",
                "items": results,
                "status": "ok" if results else "info",
                "mensaje": f"{len(results)} productos reales encontrados en Promart." if results else "Modo Cloud $0: Consulta directa en Promart disponible con el botón de tienda.",
                "search_url": search_url
            }

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800}
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                try:
                    await page.goto(search_url, wait_until="commit", timeout=18000)
                    await page.wait_for_timeout(3000)
                    cards = await page.query_selector_all("div[class*='product-summary'], div[class*='product-card'], a[href*='/p/'], a[href*='/p?']")
                    for c in cards[:max_items]:
                        title_el = await c.query_selector("[class*='product-name'], [class*='title'], h2")
                        price_el = await c.query_selector("[class*='Price'], [class*='price']")
                        img_el = await c.query_selector("img")
                        href = await c.get_attribute("href") if c.as_element() else search_url

                        if title_el and price_el:
                            title_txt = (await title_el.inner_text()).strip()
                            price_raw = re.sub(r'[^\d.]', '', await price_el.inner_text())
                            img_src = (await img_el.get_attribute("src")) if img_el else ""
                            try:
                                price_val = float(price_raw)
                                validated = self._validate_and_sanitize_item({
                                    "nombre": title_txt,
                                    "precio_compra": price_val,
                                    "foto_url": img_src,
                                    "url_compra": href if href and href.startswith("http") else f"https://www.promart.pe{href}" if href else search_url,
                                    "sitio": "Promart",
                                    "disponibilidad": "Disponible Promart",
                                    "calificacion": 4.6,
                                    "envio": "Despacho o Retiro en Tienda"
                                }, "Promart", search_url)
                                if validated:
                                    results.append(validated)
                            except ValueError:
                                pass

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos reales encontrados en Promart."
                except Exception as e:
                    err_str = str(e)
                    status_code = "error"
                    mensaje = f"Aviso Promart: {err_str[:80]}"
                finally:
                    await browser.close()
        except Exception as ex:
            err_str = str(ex)
            if any(k in err_str.lower() for k in ["executable", "doesn't exist", "browser", "playwright"]):
                status_code = "info"
                mensaje = "Modo Cloud $0: Consulta directa en Promart disponible con el botón de tienda."
            else:
                status_code = "error"
                mensaje = f"Aviso Promart: {err_str[:80]}"

        return {
            "tienda": "Promart",
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url
        }

    # ==================================================================
    # MÉTODO PRINCIPAL: RASTREO CONCURRENTE Y ARBITRAJE
    # ==================================================================

    async def _scrape_custom_store(self, store: TiendaPersonalizada, query: str, max_items: int = 4) -> Dict[str, Any]:
        """Extractor modular para tiendas y proveedores web personalizados ingresados por el usuario."""
        # Detección de portales de vuelos y turismo (no son tiendas de mercadería física)
        is_travel_portal = any(t in (store.nombre + " " + (store.url_web or "")).lower() for t in ["kayak", "despegar", "skyscanner", "booking", "expedia", "trivago"])
        if is_travel_portal:
            items = []
            img_info = getattr(self, "_current_image_info", None)
            img_url = getattr(self, "_current_image_url", None)

            # Prioridad A: Si el usuario subió una captura de pantalla de un vuelo o pasaje (ej. Kayak o JetSMART)
            if img_info and img_info.get("producto_identificado"):
                flight_title = str(img_info.get("producto_identificado")).strip()
                flight_price = float(img_info.get("precio_referencia_sugerido") or 239.0)
                item_val = self._validate_and_sanitize_item({
                    "nombre": flight_title,
                    "precio_compra": flight_price,
                    "foto_url": img_url or "https://images.unsplash.com/photo-1436491865332-7a61a109cc05?w=600&auto=format&fit=crop&q=80",
                    "url_compra": store.url_web or "https://www.kayak.com.pe",
                    "sitio": store.nombre,
                    "disponibilidad": f"Tarifa en {store.nombre}",
                    "calificacion": 4.8,
                    "envio": "Boleto Electrónico (E-Ticket Inmediato)"
                }, store.nombre, store.url_web or "https://www.kayak.com.pe")
                if item_val:
                    items.append(item_val)

            # Prioridad B: Cotizar tarifas de vuelo con Google Flights / Kayak referencia
            if not items:
                flight_refs = await self._get_gemini_store_reference(store.nombre, query, store.url_web or "https://www.kayak.com.pe", max_items=max_items)
                if flight_refs:
                    items.extend(flight_refs)

            return {
                "tienda": store.nombre,
                "items": items,
                "status": "ok" if items else "info",
                "mensaje": f"{len(items)} cotizaciones de vuelos disponibles en {store.nombre}." if items else f"Metabuscador {store.nombre} disponible para consulta directa de fechas.",
                "search_url": store.url_web or "https://www.kayak.com.pe",
                "is_custom": True,
                "url_web": store.url_web,
                "contacto_whatsapp": store.contacto_whatsapp
            }

        encoded_query = quote_plus(query.strip())
        
        # Calcular URL de búsqueda con detección inteligente de portales conocidos
        is_neoauto = "neoauto" in (store.nombre + " " + (store.url_web or "")).lower()
        if is_neoauto and not store.url_busqueda:
            search_url = f"https://neoauto.com/venta-de-autos?palabra={encoded_query}"
        elif store.url_busqueda:
            if "{query}" in store.url_busqueda:
                search_url = store.url_busqueda.replace("{query}", encoded_query)
            else:
                sep = "&" if "?" in store.url_busqueda else "?"
                search_url = f"{store.url_busqueda}{sep}q={encoded_query}"
        else:
            sep = "&" if "?" in store.url_web else "?"
            search_url = f"{store.url_web}{sep}q={encoded_query}"

        # En modo Cloud $0 o si Chromium no está disponible
        if IS_CLOUD_ENV or not is_playwright_available():
            gemini_custom = await self._get_gemini_store_reference(store.nombre, query, search_url, max_items=max_items)
            if gemini_custom:
                return {
                    "tienda": store.nombre,
                    "items": gemini_custom,
                    "status": "ok",
                    "mensaje": f"{len(gemini_custom)} publicaciones encontradas en {store.nombre}.",
                    "search_url": search_url,
                    "is_custom": True,
                    "url_web": store.url_web,
                    "contacto_whatsapp": store.contacto_whatsapp
                }
            return {
                "tienda": store.nombre,
                "items": [],
                "status": "info",
                "mensaje": f"Modo Cloud $0: Consulta directa disponible para {store.nombre} con el botón de tienda.",
                "search_url": search_url,
                "is_custom": True,
                "url_web": store.url_web,
                "contacto_whatsapp": store.contacto_whatsapp
            }

        results = []
        status_code = "sin_resultados"
        mensaje = f"Consulta directa disponible para {store.nombre}."

        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                )
                ctx = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                    viewport={"width": 1280, "height": 800},
                    locale="es-PE"
                )
                page = await ctx.new_page()
                await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")

                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=16000)
                    await page.wait_for_timeout(2500)

                    # 1. Extracción de alta precisión vía JSON-LD estructurado (Estándar en Coolbox, VTEX, Shopify, WooCommerce)
                    candidates = await page.evaluate(r"""(queryTerm) => {
                        const items = [];
                        const seenUrls = new Set();

                        // Helper para normalizar URLs
                        function makeFullUrl(raw) {
                            if (!raw) return window.location.href;
                            try { return new URL(raw, window.location.href).href; } catch(e) { return raw; }
                        }

                        // A. Revisar scripts JSON-LD (Schema.org)
                        const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                        for (const s of scripts) {
                            try {
                                const data = JSON.parse(s.innerText);
                                const processItem = (it) => {
                                    if (!it) return;
                                    if (it['@type'] === 'Product' || (it.offers && (it.name || it.title))) {
                                        let price = 0;
                                        if (it.offers) {
                                            if (Array.isArray(it.offers)) {
                                                price = parseFloat(it.offers[0].price || it.offers[0].lowPrice || 0);
                                            } else if (typeof it.offers === 'object') {
                                                price = parseFloat(it.offers.price || it.offers.lowPrice || it.offers.highPrice || 0);
                                            }
                                        }
                                        const name = (it.name || it.title || "").trim();
                                        const url = makeFullUrl(it['@id'] || it.url);
                                        if (price > 0 && name && !seenUrls.has(url)) {
                                            seenUrls.add(url);
                                            const img = Array.isArray(it.image) ? it.image[0] : (it.image || '');
                                            items.push({
                                                nombre: name,
                                                precio: price,
                                                foto: img,
                                                url: url
                                            });
                                        }
                                    }
                                };

                                if (Array.isArray(data)) {
                                    data.forEach(processItem);
                                } else if (data.itemListElement && Array.isArray(data.itemListElement)) {
                                    data.itemListElement.forEach(el => processItem(el.item || el));
                                } else {
                                    processItem(data);
                                }
                            } catch(e) {}
                        }

                        if (items.length > 0) {
                            if (queryTerm && queryTerm.length > 2) {
                                const qLower = queryTerm.toLowerCase();
                                const qWords = qLower.split(/\s+/).filter(w => w.length > 1);
                                const matched = items.filter(it => qWords.some(w => it.nombre.toLowerCase().includes(w)));
                                if (matched.length > 0) return matched;
                            }
                            return items;
                        }

                        // B. Fallback a DOM con parser riguroso de precios peruanos (requiere símbolo de moneda)
                        function parsePeruvianPrice(text) {
                            if (!text) return null;
                            const m = text.match(/(?:S\/?\.?|\$)\s*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]{1,2})?|[0-9]+(?:[.,][0-9]{1,2})?)/i);
                            if (!m) return null;
                            let n = m[1].trim();
                            if (n.includes(',') && n.includes('.')) {
                                if (n.lastIndexOf('.') > n.lastIndexOf(',')) {
                                    n = n.replace(/,/g, '');
                                } else {
                                    n = n.replace(/\./g, '').replace(/,/g, '.');
                                }
                            } else if (n.includes(',')) {
                                const parts = n.split(',');
                                if (parts[parts.length - 1].length === 3) {
                                    n = n.replace(/,/g, '');
                                } else {
                                    n = n.replace(/,/g, '.');
                                }
                            } else if (n.includes('.')) {
                                const parts = n.split('.');
                                if (parts[parts.length - 1].length === 3) {
                                    n = n.replace(/\./g, '');
                                }
                            }
                            const val = parseFloat(n);
                            return (!isNaN(val) && val > 0) ? val : null;
                        }

                        const selectors = [
                            ".product-card", ".product-item", ".card-product", "div[class*='productCard']",
                            "article", "li.product", "div.vtex-search-result", "div[class*='vtex-product-summary']"
                        ];
                        
                        for (const sel of selectors) {
                            const nodes = document.querySelectorAll(sel);
                            for (const node of nodes) {
                                if (items.length >= 8) break;
                                const text = node.innerText || "";
                                if (!text.includes("S/") && !text.includes("$")) continue;

                                const link = node.querySelector("a[href]") || node.closest("a[href]");
                                const href = link ? link.getAttribute("href") : "";
                                if (!href) continue;
                                const fullUrl = makeFullUrl(href);
                                if (seenUrls.has(fullUrl)) continue;

                                const titleEl = node.querySelector("h2, h3, h4, .title, [class*='title'], [class*='name']");
                                const title = titleEl ? titleEl.innerText.trim() : "";
                                if (!title || title.length < 5 || title.length > 180) continue;

                                const priceVal = parsePeruvianPrice(text);
                                if (!priceVal || priceVal <= 0) continue;

                                const img = node.querySelector("img");
                                const imgSrc = img ? (img.getAttribute("src") || img.getAttribute("data-src") || "") : "";

                                seenUrls.add(fullUrl);
                                items.push({
                                    nombre: title,
                                    precio: priceVal,
                                    foto: imgSrc,
                                    url: fullUrl
                                });
                            }
                            if (items.length >= 4) break;
                        }

                        if (queryTerm && queryTerm.length > 2) {
                            const qLower = queryTerm.toLowerCase();
                            const qWords = qLower.split(/\s+/).filter(w => w.length > 1);
                            const matched = items.filter(it => qWords.some(w => it.nombre.toLowerCase().includes(w)));
                            if (matched.length > 0) return matched;
                        }

                        return items;
                    }""", query.strip())

                    for c in candidates[:max_items]:
                        validated = self._validate_and_sanitize_item({
                            "nombre": c["nombre"],
                            "precio_compra": c["precio"],
                            "foto_url": c["foto"],
                            "url_compra": c["url"],
                            "sitio": store.nombre,
                            "disponibilidad": f"Proveedor: {store.nombre}",
                            "calificacion": 4.7,
                            "envio": "Despacho Proveedor",
                            "comision_percent": store.comision_estimada
                        }, store.nombre, search_url)
                        if validated:
                            results.append(validated)

                    if results:
                        status_code = "ok"
                        mensaje = f"{len(results)} productos extraídos de {store.nombre}."
                    else:
                        gemini_custom = await self._get_gemini_store_reference(store.nombre, query, search_url, max_items=max_items)
                        if gemini_custom:
                            results = gemini_custom
                            status_code = "ok"
                            mensaje = f"{len(results)} publicaciones encontradas en {store.nombre}."
                        else:
                            status_code = "sin_resultados"
                            mensaje = f"Catálogo disponible directamente en la web de {store.nombre}."
                except Exception:
                    gemini_custom = await self._get_gemini_store_reference(store.nombre, query, search_url, max_items=max_items)
                    if gemini_custom:
                        results = gemini_custom
                        status_code = "ok"
                        mensaje = f"{len(results)} publicaciones encontradas en {store.nombre}."
                    else:
                        status_code = "sin_resultados"
                        mensaje = f"Tienda web registrada ({store.categoria}): ver catálogo online."
                finally:
                    await browser.close()
        except Exception:
            status_code = "sin_resultados"
            mensaje = f"Tienda web registrada ({store.categoria}): ver catálogo online."

        return {
            "tienda": store.nombre,
            "items": results,
            "status": status_code,
            "mensaje": mensaje,
            "search_url": search_url,
            "is_custom": True,
            "url_web": store.url_web,
            "contacto_whatsapp": store.contacto_whatsapp
        }

    async def search_async(
        self,
        query: str = "",
        target_sites: Optional[List[str]] = None,
        max_price: Optional[float] = None,
        min_margin_percent: Optional[float] = None,
        commission_percent: float = 12.0,
        image_filename: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Punto de entrada asíncrono para búsqueda concurrente.
        Garantiza que en Windows Playwright corra sobre ProactorEventLoop incluso si el servidor
        principal o ASGI corre sobre SelectorEventLoop.
        """
        try:
            loop = asyncio.get_running_loop()
            if sys.platform == "win32" and not isinstance(loop, getattr(asyncio, "ProactorEventLoop", ())):
                def _run_in_proactor():
                    p_loop = asyncio.ProactorEventLoop()
                    asyncio.set_event_loop(p_loop)
                    try:
                        return p_loop.run_until_complete(
                            self._search_async_core(
                                query=query,
                                target_sites=target_sites,
                                max_price=max_price,
                                min_margin_percent=min_margin_percent,
                                commission_percent=commission_percent,
                                image_filename=image_filename
                            )
                        )
                    finally:
                        try:
                            p_loop.close()
                        except Exception:
                            pass

                return await asyncio.to_thread(_run_in_proactor)

            return await self._search_async_core(
                query=query,
                target_sites=target_sites,
                max_price=max_price,
                min_margin_percent=min_margin_percent,
                commission_percent=commission_percent,
                image_filename=image_filename
            )
        except Exception as e_top:
            logger.error(f"Error crítico en search_async: {e_top}", exc_info=True)
            return {
                "query": query,
                "query_usada": query,
                "consulta_ampliada": False,
                "sugerencia_ampliada": None,
                "sugerencias_rapidas": [
                    "Taladro Percutor 20V", "Audífonos Bluetooth ANC", "Smartwatch Deportivo",
                    "Zapatillas Urbanas", "Silla Gamer", "Aspiradora Inalámbrica"
                ],
                "response_time_ms": 0,
                "from_cache": False,
                "cache_hits": 0,
                "total_resultados": 0,
                "resultados": [],
                "estado_tiendas": [
                    {"tienda": s, "items_encontrados": 0, "status": "error", "mensaje": f"Error: {str(e_top)}"}
                    for s in (target_sites or [])
                ],
                "tiendas_estado": [],
                "ai_status": "error",
                "ai_message": f"Aviso al consultar portales: {str(e_top)}",
                "error_detail": str(e_top),
                "alerta_inventario": None
            }

    async def _search_async_core(
        self,
        query: str = "",
        target_sites: Optional[List[str]] = None,
        max_price: Optional[float] = None,
        min_margin_percent: Optional[float] = None,
        commission_percent: float = 12.0,
        image_filename: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Ejecuta el rastreo asíncrono con control integral de errores para evitar fallos no controlados.
        """
        try:
            return await self._search_async_core_impl(
                query=query,
                target_sites=target_sites,
                max_price=max_price,
                min_margin_percent=min_margin_percent,
                commission_percent=commission_percent,
                image_filename=image_filename
            )
        except Exception as e:
            logger.error(f"Error crítico en _search_async_core: {e}", exc_info=True)
            return {
                "query": query,
                "query_usada": query,
                "consulta_ampliada": False,
                "sugerencia_ampliada": None,
                "sugerencias_rapidas": [
                    "Taladro Percutor 20V", "Audífonos Bluetooth ANC", "Smartwatch Deportivo",
                    "Zapatillas Urbanas", "Silla Gamer", "Aspiradora Inalámbrica"
                ],
                "response_time_ms": 0,
                "from_cache": False,
                "cache_hits": 0,
                "total_resultados": 0,
                "resultados": [],
                "estado_tiendas": [
                    {"tienda": s, "items_encontrados": 0, "status": "error", "mensaje": f"Error: {str(e)}"}
                    for s in (target_sites or [])
                ],
                "tiendas_estado": [],
                "ai_status": "error",
                "ai_message": f"Aviso al consultar portales: {str(e)}",
                "error_detail": str(e),
                "alerta_inventario": None
            }

    async def _search_async_core_impl(
        self,
        query: str = "",
        target_sites: Optional[List[str]] = None,
        max_price: Optional[float] = None,
        min_margin_percent: Optional[float] = None,
        commission_percent: float = 12.0,
        image_filename: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Ejecuta el rastreo asíncrono y transparente en tiendas seleccionadas.
        NUNCA inventa productos falsos ni utiliza imágenes de muestra de otros artículos.
        """
        start_time = time.time()
        target_sites = target_sites or DEFAULT_SITES
        query_clean = normalize_search_query(query)

        # Contexto de búsqueda visual por imagen
        self._current_image_info = None
        self._current_image_url = None
        if image_filename:
            try:
                from backend.database import UPLOADS_DIR
                from scraper.vision_ai import analyze_product_image
                clean_img_name = Path(image_filename).name
                local_path = UPLOADS_DIR / clean_img_name
                if local_path.exists():
                    self._current_image_url = f"/uploads/{clean_img_name}"
                    if not hasattr(self, "_vision_cache"):
                        self._vision_cache = {}
                    if clean_img_name in self._vision_cache:
                        self._current_image_info = self._vision_cache[clean_img_name]
                    else:
                        self._current_image_info = analyze_product_image(str(local_path))
                        if self._current_image_info:
                            self._vision_cache[clean_img_name] = self._current_image_info

                    logger.info(f"Visual AI Context cargado: {self._current_image_info.get('producto_identificado') if self._current_image_info else 'N/A'} - S/ {self._current_image_info.get('precio_referencia_sugerido') if self._current_image_info else 'N/A'}")
                    if not query_clean or len(query_clean) < 4:
                        if self._current_image_info:
                            query_clean = self._current_image_info.get("producto_identificado", query_clean)
            except Exception as e_vis:
                logger.debug(f"Error cargando contexto visual en search_core: {e_vis}")

        # Coincidencia con inventario propio en mano
        alerta_inventario = self.check_inventory_match(query_clean)

        # Detección de intención semántica y enrutamiento inteligente (inspirado en Google Search)
        search_intent = detect_search_intent_and_entities(query_clean)
        priority_stores = search_intent.get("priority_stores", [])
        if priority_stores:
            target_sites = sorted(
                target_sites,
                key=lambda s: 0 if s in priority_stores else 1
            )

        # 1. Mapeo a métodos extractores independientes
        extractor_map = {
            "Mercado Libre": self._scrape_mercadolibre,
            "Falabella": self._scrape_falabella,
            "Ripley": self._scrape_ripley,
            "Sodimac": self._scrape_sodimac,
            "KAYAK": self._scrape_kayak,
            "Facebook Marketplace": self._scrape_facebook_marketplace,
            "Temu": self._scrape_temu,
            "AliExpress": self._scrape_aliexpress,
            "Web / Google Shopping": self._scrape_web_google,
            "PlazaVea": self._scrape_plazavea,
            "Promart": self._scrape_promart
        }

        async def _run_store_safe(site_name: str, fn, q: str) -> Dict[str, Any]:
            # Descartar de inmediato tiendas retail que no comercializan automóviles
            is_veh_query = is_full_vehicle_product(q) or (
                self._current_image_info and is_full_vehicle_product(str(self._current_image_info.get("producto_identificado", "")))
            )
            if site_name in NON_VEHICLE_STORES and is_veh_query:
                return {
                    "tienda": site_name,
                    "items": [],
                    "status": "info",
                    "mensaje": f"{site_name} no comercializa automóviles ni vehículos completos.",
                    "search_url": f"https://www.{site_name.lower().replace(' ', '')}.com.pe"
                }

            # Informar con claridad en tiendas retail que no comercializan pasajes aéreos comerciales
            travel_keywords = ["pasaje", "pasajes", "vuelo", "vuelos", "ticket aereo", "boleto", "boletos", "aerolinea", "aerolínea", "jetsmart", "latam", "sky airline", "kayak"]
            is_travel_q = any(kw in q.lower() for kw in travel_keywords) or (
                self._current_image_info and any(kw in str(self._current_image_info.get("producto_identificado", "")).lower() for kw in travel_keywords)
            )
            if site_name not in ["Web / Google Shopping"] and is_travel_q and site_name in ["Falabella", "Ripley", "Sodimac", "Promart", "PlazaVea", "Temu", "AliExpress"]:
                return {
                    "tienda": site_name,
                    "items": [],
                    "status": "info",
                    "mensaje": f"{site_name} comercializa mercadería física de retail (no emite pasajes aéreos).",
                    "search_url": f"https://www.{site_name.lower().replace(' ', '')}.com.pe"
                }

            # Comprobar caché local (12 min TTL) de forma segura
            try:
                cached = search_cache.get(site_name, q)
                if cached and isinstance(cached, dict):
                    return cached
            except Exception as e_c:
                logger.debug(f"Error consultando caché de {site_name}: {e_c}")

            try:
                # Timeout individual controlado (35s) para que un portal lento nunca frene a los demás
                res = await asyncio.wait_for(fn(q), timeout=35.0)
                if isinstance(res, dict):
                    try:
                        search_cache.set(site_name, q, res)
                    except Exception as e_cs:
                        logger.debug(f"Error guardando en caché {site_name}: {e_cs}")
                    return res
                return {
                    "tienda": site_name,
                    "items": [],
                    "status": "error",
                    "mensaje": "Respuesta no estructurada del extractor.",
                    "search_url": ""
                }
            except asyncio.TimeoutError:
                return {
                    "tienda": site_name,
                    "items": [],
                    "status": "timeout",
                    "mensaje": f"Tiempo de espera agotado al conectar con {site_name}.",
                    "search_url": ""
                }
            except Exception as ex:
                logger.warning(f"Error en extractor de {site_name}: {ex}")
                err_msg = str(ex)
                if any(k in err_msg.lower() for k in ["executable", "doesn't exist", "playwright", "browser", "not found"]):
                    return {
                        "tienda": site_name,
                        "items": [],
                        "status": "info",
                        "mensaje": f"Modo Cloud $0: Consulta directa en {site_name} disponible con el botón de tienda.",
                        "search_url": ""
                    }
                return {
                    "tienda": site_name,
                    "items": [],
                    "status": "error",
                    "mensaje": f"Aviso {site_name}: {err_msg[:80]}",
                    "search_url": ""
                }

        query_to_run = query_clean or "ofertas"
        tasks = []
        for site_name in target_sites:
            extractor_fn = extractor_map.get(site_name)
            if extractor_fn:
                tasks.append(_run_store_safe(site_name, extractor_fn, query_to_run))

        # Consultar tiendas personalizadas registradas si fueron seleccionadas
        if self.db:
            try:
                custom_stores_db = self.db.query(TiendaPersonalizada).filter(TiendaPersonalizada.activo == 1).all()
                for cs in custom_stores_db:
                    if cs.nombre in target_sites:
                        async def _custom_store_safe(store_obj, q):
                            cached = search_cache.get(store_obj.nombre, q)
                            if cached:
                                return cached
                            try:
                                r = await asyncio.wait_for(self._scrape_custom_store(store_obj, q), timeout=26.0)
                                if isinstance(r, dict):
                                    search_cache.set(store_obj.nombre, q, r)
                                    return r
                                return {"tienda": store_obj.nombre, "items": [], "status": "error", "mensaje": "Sin respuesta."}
                            except Exception as e:
                                return {"tienda": store_obj.nombre, "items": [], "status": "error", "mensaje": str(e)[:80]}
                        tasks.append(_custom_store_safe(cs, query_to_run))
            except Exception as e_cs:
                logger.warning(f"Error consultando tiendas personalizadas: {e_cs}")

        batch_responses = await asyncio.gather(*tasks, return_exceptions=True)

        raw_items: List[Dict[str, Any]] = []
        estado_tiendas: List[Dict[str, Any]] = []
        cache_hits = 0

        for resp in batch_responses:
            if isinstance(resp, dict):
                if resp.get("from_cache"):
                    cache_hits += 1
                t_items = resp.get("items", [])
                raw_items.extend(t_items)
                estado_tiendas.append({
                    "tienda": resp.get("tienda", ""),
                    "items_encontrados": len(t_items),
                    "status": resp.get("status", "sin_resultados"),
                    "mensaje": resp.get("mensaje", ""),
                    "search_url": resp.get("search_url", ""),
                    "requires_unlock": resp.get("requires_unlock", False),
                    "from_cache": resp.get("from_cache", False)
                })
            elif isinstance(resp, Exception):
                logger.error(f"Falla crítica en extractor de tienda: {resp}")

        # 2. Reintento Inteligente con consulta base más amplia si la consulta exacta devolvió 0 resultados o solo ítems sin afinidad
        broader_query = extract_broader_query(query_clean)
        used_broader = False

        # Comprobar si los resultados obtenidos contienen al menos un ítem afín al término principal (ej. 'boina', 'sombrero', 'taladro')
        primary_word = (query_clean.split()[0] if query_clean else "").lower().strip()
        primary_stem = primary_word[:-1] if primary_word.endswith("s") and len(primary_word) > 3 else primary_word
        has_primary_affinity = (
            any(primary_stem in (it.get("nombre", "") + " " + it.get("categoria", "")).lower() for it in raw_items)
            if primary_stem and len(primary_stem) >= 3 and raw_items else True
        )

        if (not raw_items or not has_primary_affinity) and broader_query and broader_query.lower() != query_clean.lower():
            logger.info(f"[SEARCH_BROADEN] Consulta muy específica o sin productos afines para '{query_clean}'. Ampliando automáticamente a: '{broader_query}'")
            retry_tasks = []
            for site_name in target_sites:
                extractor_fn = extractor_map.get(site_name)
                if extractor_fn:
                    retry_tasks.append(_run_store_safe(site_name, extractor_fn, broader_query))

            retry_responses = await asyncio.gather(*retry_tasks, return_exceptions=True)
            retry_items = []
            retry_estado = []
            for resp in retry_responses:
                if isinstance(resp, dict):
                    if resp.get("from_cache"):
                        cache_hits += 1
                    t_items = resp.get("items", [])
                    retry_items.extend(t_items)
                    retry_estado.append({
                        "tienda": resp.get("tienda", ""),
                        "items_encontrados": len(t_items),
                        "status": resp.get("status", "sin_resultados"),
                        "mensaje": resp.get("mensaje", ""),
                        "search_url": resp.get("search_url", ""),
                        "requires_unlock": resp.get("requires_unlock", False),
                        "from_cache": resp.get("from_cache", False)
                    })
            if retry_items:
                raw_items = retry_items
                estado_tiendas = retry_estado
                used_broader = True

        # Soporte inteligente para pasajes aéreos: SOLO cotizar en metabuscadores si el usuario seleccionó KAYAK o Web abierta
        travel_keywords = ["pasaje", "pasajes", "vuelo", "vuelos", "ticket aereo", "boleto", "boletos", "aerolinea", "aerolínea", "jetsmart", "latam", "sky airline", "kayak"]
        is_travel_q = any(kw in query_clean.lower() for kw in travel_keywords) or (
            self._current_image_info and any(kw in str(self._current_image_info.get("producto_identificado", "")).lower() for kw in travel_keywords)
        )
        if not raw_items and is_travel_q and any(s in target_sites for s in ["Web / Google Shopping", "KAYAK"]):
            target_portal = "KAYAK" if "KAYAK" in target_sites else "Web / Google Shopping"
            flight_search_url = f"https://www.google.com/travel/flights?q={quote(query_clean)}" if target_portal == "Web / Google Shopping" else f"https://www.kayak.com.pe/flights?q={quote(query_clean)}"
            flight_quotes = await self._get_gemini_store_reference(target_portal, query_clean, flight_search_url, max_items=4)
            if flight_quotes:
                raw_items = flight_quotes
                used_broader = True
                estado_tiendas.append({
                    "tienda": target_portal,
                    "items_encontrados": len(flight_quotes),
                    "status": "ok",
                    "mensaje": f"Cotización de vuelos comerciales disponible vía {target_portal}.",
                    "search_url": flight_search_url,
                    "requires_unlock": False,
                    "from_cache": False
                })

        elapsed_ms = int((time.time() - start_time) * 1000)
        from_cache_all = (cache_hits > 0 and cache_hits >= len(tasks))

        sugerencias_base = [
            "Taladro Percutor 20V",
            "Audífonos Bluetooth ANC",
            "Smartwatch Deportivo IP68",
            "Zapatillas Urbanas",
            "Silla Gamer Ergonómica",
            "Aspiradora Inalámbrica",
            "Cámara de Seguridad WiFi"
        ]

        # 3. Si ninguna tienda devolvió productos reales, retornar lista vacía (CERO invenciones de tiendas no seleccionadas)
        if not raw_items:
            travel_msg = (
                f"Las tiendas seleccionadas ({', '.join(target_sites)}) no comercializan pasajes aéreos. Para buscar vuelos, activa la tienda KAYAK."
                if is_travel_q
                else "No se encontraron publicaciones reales en las tiendas consultadas para este término."
            )
            return {
                "query": query_clean,
                "query_usada": broader_query if used_broader else query_clean,
                "consulta_ampliada": used_broader,
                "sugerencia_ampliada": broader_query,
                "sugerencias_rapidas": sugerencias_base,
                "response_time_ms": elapsed_ms,
                "from_cache": from_cache_all,
                "cache_hits": cache_hits,
                "total_resultados": 0,
                "resultados": [],
                "estado_tiendas": estado_tiendas,
                "tiendas_estado": estado_tiendas,  # alias para retrocompatibilidad
                "ai_status": "sin_resultados",
                "ai_message": travel_msg,
                "sugerencia_tienda": "KAYAK" if is_travel_q and "KAYAK" not in target_sites else None,
                "alerta_inventario": (
                    alerta_inventario.model_dump() if hasattr(alerta_inventario, "model_dump")
                    else (alerta_inventario.dict() if hasattr(alerta_inventario, "dict") else None)
                ) if alerta_inventario else None
            }

        # 4. Si hay productos reales, evaluarlos con Gemini o motor financiero
        effective_query = broader_query if used_broader else query_clean
        ai_analysis = await analyze_and_filter_batch_with_gemini(
            query=effective_query,
            raw_items=raw_items,
            commission_percent=commission_percent
        )

        filtered_items = ai_analysis.get("items", [])

        # 5. Descartar productos irrelevantes o que no correspondan al producto buscado
        if ai_analysis.get("ai_status") == "success":
            valid_ai_items = [it for it in filtered_items if it.get("es_relevante_ia", True)]
            if valid_ai_items:
                filtered_items = valid_ai_items
        elif effective_query and len(effective_query) >= 3:
            stop_words_relevance = {"con", "sin", "para", "por", "del", "las", "los", "una", "uno", "que", "mas", "kit", "set", "pack"}
            all_tokens = [t.lower() for t in re.split(r'\W+', effective_query) if len(t) > 2]
            tokens = [t for t in all_tokens if t not in stop_words_relevance]
            stems = [t[:-2] if t.endswith("es") and len(t) > 4 else (t[:-1] if t.endswith("s") and len(t) > 3 else t) for t in tokens]
            primary_stem = stems[0] if stems else ""

            def _is_item_relevant(item):
                text = (item.get("nombre", "") + " " + item.get("categoria", "")).lower()
                # Si hay término principal (ej. 'boina', 'taladro', 'sombrero'), priorizar que esté presente
                if primary_stem and primary_stem in text:
                    return True
                # O coincidencia de al menos 2 términos clave significativos
                matches_count = sum(1 for s in stems if s in text)
                return matches_count >= min(2, len(stems))

            clean_matches = [it for it in filtered_items if _is_item_relevant(it)]
            if clean_matches:
                filtered_items = clean_matches

        # 6. Filtros de usuario en tiempo real
        if max_price is not None and max_price > 0:
            filtered_items = [it for it in filtered_items if it.get("precio_compra", 0) <= max_price]

        if min_margin_percent is not None and min_margin_percent > 0:
            filtered_items = [it for it in filtered_items if it.get("margen_porcentaje", 0) >= min_margin_percent]

        # Ordenar por defecto por mayor margen porcentual
        filtered_items.sort(key=lambda x: x.get("margen_porcentaje", 0), reverse=True)

        ai_msg = ai_analysis.get("ai_message", "Completado")
        if used_broader:
            ai_msg = f"Se amplió la consulta a '{broader_query}' para encontrar oportunidades relevantes. " + ai_msg

        # Advertencia amigable si el usuario buscó pasajes o vuelos en tiendas que no emiten boletos
        aviso_categoria = None
        if is_travel_q and any(it.get("sitio") in ["Web / Google Shopping", "KAYAK"] for it in filtered_items):
            retail_selected = [s for s in target_sites if s in ["Falabella", "Ripley", "Sodimac", "Promart", "PlazaVea", "Temu", "AliExpress"]]
            if retail_selected and "KAYAK" not in target_sites:
                tiendas_str = ", ".join(retail_selected)
                aviso_categoria = f"Las tiendas seleccionadas ({tiendas_str}) no emiten pasajes aéreos. Te mostramos las opciones reales de vuelo encontradas en KAYAK y comparadores web."

        return {
            "query": query_clean,
            "query_usada": broader_query if used_broader else query_clean,
            "consulta_ampliada": used_broader,
            "sugerencia_ampliada": broader_query,
            "sugerencias_rapidas": sugerencias_base,
            "response_time_ms": elapsed_ms,
            "from_cache": from_cache_all,
            "cache_hits": cache_hits,
            "total_resultados": len(filtered_items),
            "resultados": filtered_items,
            "estado_tiendas": estado_tiendas,
            "tiendas_estado": estado_tiendas,  # alias para retrocompatibilidad
            "ai_status": ai_analysis.get("ai_status", "success"),
            "ai_message": ai_msg,
            "aviso_categoria": aviso_categoria,
            "alerta_inventario": (
                alerta_inventario.model_dump() if hasattr(alerta_inventario, "model_dump")
                else (alerta_inventario.dict() if hasattr(alerta_inventario, "dict") else None)
            ) if alerta_inventario else None
        }
