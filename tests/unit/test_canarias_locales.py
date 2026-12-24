"""
Tests del parser de festivos locales de Canarias (sin internet)
"""

from scrapers.ccaa.canarias.locales import CanariasLocalesScraper


def _parsear(*lineas):
    html = ''.join(f'<p>\n{linea}\n</p>\n' for linea in lineas)
    festivos = CanariasLocalesScraper(year=2027).parse_festivos(html)
    return [(f['municipio'], f['fecha'], f['descripcion']) for f in festivos]


def test_festivo_sin_dos_puntos():
    """La Orden de 2027 omite los dos puntos en un festivo de Garachico."""
    assert _parsear(
        'GARACHICO.',
        '24 de junio: Festividad de San Juan.',
        '26 de julio Festividad de Santa Ana.',
        'GARAFÍA.',
        '14 de junio: Festividad de San Antonio del Monte.',
    ) == [
        ('GARACHICO', '2027-06-24', 'Festividad de San Juan.'),
        ('GARACHICO', '2027-07-26', 'Festividad de Santa Ana.'),
        ('GARAFÍA', '2027-06-14', 'Festividad de San Antonio del Monte.'),
    ]


def test_prosa_con_fecha_no_es_festivo():
    """Las fechas citadas en el texto de la Orden no son festivos."""
    assert _parsear(
        'FIRGAS.',
        '17 de agosto: Festividad de San Roque.',
        '7 de agosto de 2026, publicada en el Boletín Oficial de Canarias',
        '21 de septiembre, sobre jornadas especiales de trabajo',
    ) == [('FIRGAS', '2027-08-17', 'Festividad de San Roque.')]
