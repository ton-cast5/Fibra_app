"""Normalización y validación de teléfonos E.164 para el portal cliente."""
from __future__ import annotations

import re
import unicodedata

_E164_RE = re.compile(r'^\+[1-9]\d{7,14}$')
_DIGITS_RE = re.compile(r'\D+')


def nombre_norm(valor: str | None) -> str:
    """Normaliza nombre para comparación (sin acentos, minúsculas, espacios colapsados)."""
    if not valor:
        return ''
    text = unicodedata.normalize('NFKD', str(valor))
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r'\s+', ' ', text.strip().lower())
    return text


def normalizar_e164(valor: str | None, default_region: str = '52') -> str | None:
    """
    Convierte entrada libre a E.164.
    México por defecto (+52). Acepta ya-formateados +52..., 10 dígitos locales, 521...
    """
    if valor is None:
        return None
    raw = str(valor).strip()
    if not raw:
        return None

    if raw.startswith('+'):
        digits = _DIGITS_RE.sub('', raw[1:])
        candidate = f'+{digits}'
        return candidate if _E164_RE.match(candidate) else None

    digits = _DIGITS_RE.sub('', raw)
    if not digits:
        return None

    if digits.startswith('00'):
        digits = digits[2:]

    if len(digits) == 10 and default_region == '52':
        candidate = f'+52{digits}'
    elif digits.startswith(default_region) and len(digits) >= 11:
        candidate = f'+{digits}'
    elif len(digits) >= 8:
        candidate = f'+{digits}'
    else:
        return None

    return candidate if _E164_RE.match(candidate) else None


def es_e164(valor: str | None) -> bool:
    return bool(valor and _E164_RE.match(str(valor).strip()))


def enmascarar_telefono(e164: str | None) -> str:
    if not e164:
        return '***'
    digits = re.sub(r'\D', '', e164)
    if len(digits) < 4:
        return '***'
    return f'***{digits[-4:]}'
