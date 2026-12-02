"""
Registro de categorías y metadatos de Marketplace para KipuStock.
Diseñado a partir del análisis de Facebook Marketplace (Vehículos/Autos) con REA,
adaptado al mercado peruano y extensible a futuras categorías.
"""

from typing import Dict, List, Any

MARKETPLACE_CATEGORIES: List[Dict[str, Any]] = [
    {
        "slug": "Vehículos",
        "label": "Vehículos y Autos",
        "icon": "🚗",
        "featured": True,
        "default_currency": "USD",
        "subcategories": [
            "Sedanes",
            "SUVs",
            "Hatchbacks",
            "Camionetas / Pick-up",
            "Motos",
            "Cupés",
            "Minivans",
            "Convertibles",
            "Familiares",
            "Todoterreno",
            "Remolques",
        ],
    },
    {
        "slug": "Electrónica",
        "label": "Electrónica",
        "icon": "📱",
        "featured": False,
        "default_currency": "PEN",
        "subcategories": ["Celulares", "Laptops", "Audio", "Accesorios", "Gaming"],
    },
    {
        "slug": "Hogar",
        "label": "Hogar y Electro",
        "icon": "🏠",
        "featured": False,
        "default_currency": "PEN",
        "subcategories": ["Muebles", "Electrodomésticos", "Herramientas", "Decoración"],
    },
    {
        "slug": "Indumentaria",
        "label": "Moda e Indumentaria",
        "icon": "👕",
        "featured": False,
        "default_currency": "PEN",
        "subcategories": ["Ropa", "Calzado", "Accesorios"],
    },
    {
        "slug": "Deportes",
        "label": "Deportes y Aire Libre",
        "icon": "⚽",
        "featured": False,
        "default_currency": "PEN",
        "subcategories": ["Bicicletas", "Fitness", "Camping"],
    },
    {
        "slug": "General",
        "label": "Catálogo General",
        "icon": "📦",
        "featured": False,
        "default_currency": "PEN",
        "subcategories": ["Varios"],
    },
]

VEHICLE_BRANDS: List[str] = [
    "Toyota",
    "Hyundai",
    "Kia",
    "Nissan",
    "Honda",
    "Mazda",
    "Suzuki",
    "Chevrolet",
    "Volkswagen",
    "Mitsubishi",
    "Ford",
    "Subaru",
    "Changan",
    "Chery",
    "DFSK",
    "MG",
    "Geely",
    "JAC",
    "BMW",
    "Mercedes-Benz",
    "Audi",
    "Volvo",
    "Jeep",
    "Renault",
    "Peugeot",
    "Otra",
]

VEHICLE_TRANSMISSIONS: List[str] = [
    "Automática",
    "Mecánica",
    "Secuencial / CVT",
]

VEHICLE_FUELS: List[str] = [
    "Gasolina",
    "Diésel",
    "GLP (Dual)",
    "GNV (Dual)",
    "Híbrido",
    "Eléctrico",
]

VEHICLE_CONDITIONS: List[str] = [
    "Usado - Excelente",
    "Usado - Bueno",
    "Seminuevo",
    "Nuevo 0 km",
]

PERU_CITIES: List[str] = [
    "Lima",
    "Arequipa",
    "Trujillo",
    "Chiclayo",
    "Piura",
    "Cusco",
    "Huancayo",
    "Ica",
    "Tacna",
    "Cajamarca",
    "Puno",
    "Iquitos",
    "Chimbote",
    "Ayacucho",
    "Otra ciudad",
]


def get_marketplace_taxonomy() -> Dict[str, Any]:
    return {
        "categories": MARKETPLACE_CATEGORIES,
        "vehicle_options": {
            "brands": VEHICLE_BRANDS,
            "transmissions": VEHICLE_TRANSMISSIONS,
            "fuels": VEHICLE_FUELS,
            "conditions": VEHICLE_CONDITIONS,
            "cities": PERU_CITIES,
        },
    }
