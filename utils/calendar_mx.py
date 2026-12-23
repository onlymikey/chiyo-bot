from __future__ import annotations

import re
from datetime import date
from typing import Any

MONTH_NAMES_ES: dict[int, str] = {
    1: "enero",
    2: "febrero",
    3: "marzo",
    4: "abril",
    5: "mayo",
    6: "junio",
    7: "julio",
    8: "agosto",
    9: "septiembre",
    10: "octubre",
    11: "noviembre",
    12: "diciembre",
}

WEEKDAY_NAMES_ES: dict[int, str] = {
    0: "lunes",
    1: "martes",
    2: "miércoles",
    3: "jueves",
    4: "viernes",
    5: "sábado",
    6: "domingo",
}

# Fechas culturales/relevantes en México (editable). Formato: (día, mes): (nombre, descripción).
CULTURAL_DATES_MX: dict[tuple[int, int], tuple[str, str]] = {
    (6, 1): ("Día de Reyes", "¡A partir la rosca! (A ver a quién le toca el muñeco)."),
    (2, 2): ("Día de la Candelaria", "Hoy tocan los tamales."),
    (14, 2): ("Día del Amor y la Amistad", "Un saludo a toda La Pingüina."),
    (30, 4): ("Día del Niño", "Hoy todos tienen permiso de no madurar."),
    (10, 5): ("Día de las Madres", "No olviden felicitar a sus mamás."),
    (15, 9): ("El Grito de Independencia", "¡Viva México!"),
    (31, 10): ("Halloween", "Noche de disfraces y terror."),
    (1, 11): ("Día de Todos los Santos", "Celebración previa al Día de Muertos."),
    (2, 11): ("Día de Muertos", "Pan de muerto y ofrenda."),
    (12, 12): ("Día de la Virgen de Guadalupe", "Arranca oficialmente el Guadalupe-Reyes."),
    (24, 12): ("Nochebuena", "¡Feliz Nochebuena a La Pingüina!"),
    (31, 12): ("Víspera de Año Nuevo", "¡Último día del año!"),
}

# Mensajes contextuales cálidos para fechas muy especiales. Formato: (día, mes): (emoji, título, mensaje).
SPECIAL_MESSAGES_MX: dict[tuple[int, int], tuple[str, str, str]] = {
    (1, 1): (
        "🎆",
        "¡Feliz Año Nuevo, La Pingüina!",
        "¡Arrancamos un año nuevo! Les deseo un gran año lleno de salud, metas cumplidas y muchas risas en el servidor. 🥂✨",
    ),
    (6, 1): (
        "👑",
        "¡Feliz Día de Reyes!",
        "¡Hoy toca partir la rosca! Ojalá les haya tocado buen regalo… y a ver a quién le sale el muñeco para los tamales. 🥯",
    ),
    (2, 2): (
        "🫔",
        "¡Día de la Candelaria!",
        "¡Hoy se pagan las deudas de la rosca! A disfrutar unos buenos tamales con atole en *La Pingüina*.",
    ),
    (14, 2): (
        "💖",
        "¡Feliz Día del Amor y la Amistad!",
        "Un abrazo a toda la banda de *La Pingüina*. Que la pasen excelente con su pareja, sus compas o consintiéndose a ustedes mismos.",
    ),
    (30, 4): (
        "🎈",
        "¡Feliz Día del Niño!",
        "Hoy todos en *La Pingüina* tienen permiso oficial de no madurar, echar desmadre sano y recordar buenos tiempos. 🧸",
    ),
    (1, 5): (
        "🛠️",
        "¡Feliz Día del Trabajo!",
        "Hoy toca descansar y desconectarse un rato de la chamba. ¡Disfruten su día libre en *La Pingüina*!",
    ),
    (10, 5): (
        "💐",
        "¡Feliz Día de las Madres!",
        "Un gran saludo y reconocimiento a todas las mamás. ¡No se les olvide felicitarlas y apapacharlas hoy!",
    ),
    (15, 9): (
        "🇲🇽",
        "¡Noche del Grito de Independencia!",
        "¡Hoy se arma la noche mexicana! A cenar rico, poner buen ambiente y dar el grito con todo. ¡Viva México!",
    ),
    (16, 9): (
        "🇲🇽",
        "¡Feliz Día de la Independencia!",
        "¡Viva México! Que tengan un excelente día patrio descansando o celebrando con la banda.",
    ),
    (31, 10): (
        "🎃",
        "¡Feliz Halloween!",
        "Noche de disfraces, dulces y sustos. Si se arma plan o juegos de terror en el server, ¡caigan!",
    ),
    (1, 11): (
        "🕯️",
        "¡Día de Todos los Santos!",
        "Hoy recordamos con cariño a los más pequeños y abrimos el altar para recibir estas fechas tan especiales.",
    ),
    (2, 11): (
        "💀",
        "¡Feliz Día de Muertos!",
        "Pan de muerto, cempasúchil y ofrenda lista. Un día hermoso para recordar con amor a quienes ya no están con nosotros. 🌼",
    ),
    (12, 12): (
        "✨",
        "¡Día de la Virgen de Guadalupe!",
        "¡Arranca oficialmente el maratón Guadalupe-Reyes! Que disfruten la temporada decembrina.",
    ),
    (24, 12): (
        "🎄",
        "¡Feliz Nochebuena, La Pingüina!",
        "Que pasen una noche muy cálida con sus seres queridos, cenen riquísimo y disfruten las fiestas. ✨",
    ),
    (25, 12): (
        "🎅",
        "¡Feliz Navidad a todo el servidor!",
        "¡Les deseo una muy Feliz Navidad! Que el recalentado esté increíble y que la sigan pasando de lujo hoy. 🎁❤️",
    ),
    (31, 12): (
        "🥂",
        "¡Feliz Víspera de Año Nuevo!",
        "¡Llegamos al último día del año! Gracias por todo lo que compartimos en *La Pingüina*; a despedir el año con todo y listos para el que sigue. 🎆",
    ),
}

_DATE_DD_MM_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})$")


def is_leap_year(year: int) -> bool:
    return (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)


def parse_dd_mm(raw: str) -> tuple[int, int]:
    """Parsea DD/MM (o DD-MM) validando que la fecha exista (permite 29/02)."""
    match = _DATE_DD_MM_RE.match((raw or "").strip())
    if not match:
        raise ValueError("Usa el formato `DD/MM`, por ejemplo `15/08` o `03/11`.")
    day = int(match.group(1))
    month = int(match.group(2))
    try:
        # 2024 es bisiesto, permite registrar 29/02.
        date(2024, month, day)
    except ValueError as exc:
        raise ValueError(f"La fecha `{day:02d}/{month:02d}` no existe en el calendario.") from exc
    return day, month


def format_date_es(d: date) -> str:
    weekday = WEEKDAY_NAMES_ES[d.weekday()].capitalize()
    return f"{weekday} {d.day} de {MONTH_NAMES_ES[d.month]} de {d.year}"


def format_dd_mm_es(day: int, month: int) -> str:
    return f"{day:02d} de {MONTH_NAMES_ES[month]}"


def _target_date_for_year(day: int, month: int, year: int) -> date:
    if day == 29 and month == 2 and not is_leap_year(year):
        return date(year, 2, 28)
    return date(year, month, day)


def birthday_matches_today(day: int, month: int, today: date) -> bool:
    """Devuelve True si hoy corresponde celebrar esa fecha anual (29/02 cae en 28/02 si no es bisiesto)."""
    if day == today.day and month == today.month:
        return True
    if day == 29 and month == 2 and not is_leap_year(today.year):
        return today.month == 2 and today.day == 28
    return False


def days_until_annual_date(day: int, month: int, today: date) -> int:
    """Días restantes hasta la próxima ocurrencia de (day, month) desde today."""
    candidate = _target_date_for_year(day, month, today.year)
    if candidate < today:
        candidate = _target_date_for_year(day, month, today.year + 1)
    return (candidate - today).days


def check_server_anniversary(created_local_date: date, today: date) -> int | None:
    """Si hoy es aniversario del servidor, retorna los años cumplidos (>= 1); si no, None."""
    if today.year <= created_local_date.year:
        return None
    if birthday_matches_today(created_local_date.day, created_local_date.month, today):
        return today.year - created_local_date.year
    return None


def _split_holiday_names(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in str(value).split(";") if part.strip()]


def _load_mx_holidays(years: list[int]) -> dict[date, str]:
    import holidays

    try:
        mx = holidays.country_holidays("MX", years=years, language="es")
    except Exception:
        mx = holidays.country_holidays("MX", years=years)
    return dict(mx.items())


def get_mx_holidays_for_date(target: date) -> dict[str, Any]:
    """Devuelve festivos oficiales (LFT/holidays MX), cultural editable y si hay puente."""
    official_map = _load_mx_holidays([target.year])
    official = _split_holiday_names(official_map.get(target))
    cultural = CULTURAL_DATES_MX.get((target.day, target.month))
    is_puente = bool(official) and target.weekday() in (0, 4)
    return {
        "official": official,
        "cultural": cultural,
        "is_puente": is_puente,
    }


def build_holiday_context_message(target: date, mx_info: dict[str, Any]) -> tuple[str, str] | None:
    """Devuelve (título, descripción) contextuales y cálidos para festivos y fechas especiales."""
    official: list[str] = list(mx_info.get("official") or [])
    cultural: tuple[str, str] | None = mx_info.get("cultural")
    is_puente = bool(mx_info.get("is_puente"))

    special = SPECIAL_MESSAGES_MX.get((target.day, target.month))
    if special is not None:
        emoji, title, body = special
        if official:
            joined = ", ".join(f"**{name}**" for name in official)
            puente_txt = " — ¡y además hay puente!" if is_puente else " (día de descanso oficial en México)."
            body = f"{body}\n\n🇲🇽 *{joined}*{puente_txt}"
        return f"{emoji} {title}", body

    if official:
        joined = ", ".join(f"**{name}**" for name in official)
        if is_puente:
            return (
                "🏖️ ¡Hoy es puente en México!",
                f"Hoy se conmemora {joined} y toca fin de semana largo.\n¡Disfruten el descanso en *La Pingüina*!",
            )
        return (
            "🇲🇽 ¡Hoy es día de descanso oficial!",
            f"Hoy se conmemora {joined}.\n¡Que tengan un excelente día libre en *La Pingüina*!",
        )

    if cultural is not None:
        c_name, c_desc = cultural
        return f"✨ {c_name}", c_desc

    return None


def get_upcoming_mx_holidays(today: date, limit: int = 5) -> list[dict[str, Any]]:
    """Lista los próximos días festivos oficiales de México."""
    official_map = _load_mx_holidays([today.year, today.year + 1])
    upcoming: list[dict[str, Any]] = []
    for h_date in sorted(official_map.keys()):
        if h_date < today:
            continue
        for name in _split_holiday_names(official_map[h_date]):
            upcoming.append(
                {
                    "date": h_date,
                    "name": name,
                    "days_left": (h_date - today).days,
                    "is_puente": h_date.weekday() in (0, 4),
                }
            )
            if len(upcoming) >= limit:
                return upcoming
    return upcoming
