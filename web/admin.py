"""
Panel privado de descargas (/admin).

Muestra de qué comunidades, municipios y años se descargan calendarios, entre
fechas. Se entra con ADMIN_SECRET y no enseña ningún dato de los usuarios.
"""

import csv
import hashlib
import hmac
import io
import os
import threading
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Blueprint, Response, current_app, redirect, render_template, request,
    session, url_for
)

from web.analytics import ZONA_PANEL, get_informe, get_opciones

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

# ---------------------------------------------------------------------------
# Acceso
# ---------------------------------------------------------------------------
MAX_INTENTOS = 10
VENTANA_INTENTOS = 15 * 60  # segundos
DURACION_SESION = 12 * 60 * 60  # segundos

_intentos = []
_intentos_lock = threading.Lock()


def _firma(caduca: int) -> str:
    """
    Prueba de acceso que se guarda en la cookie. Deriva de ADMIN_SECRET, así
    que cambiar la clave cierra las sesiones abiertas.
    """
    secreto = os.environ.get('ADMIN_SECRET', '')
    return hmac.new(secreto.encode(), f'panel-admin:{caduca}'.encode(),
                    hashlib.sha256).hexdigest()


def _autorizado() -> bool:
    if not os.environ.get('ADMIN_SECRET'):
        return False
    caduca = session.get('admin_caduca')
    firma = session.get('admin_firma')
    if not isinstance(caduca, int) or not isinstance(firma, str):
        return False
    return caduca > time.time() and hmac.compare_digest(firma, _firma(caduca))


def _consumir_intento() -> bool:
    """
    Apunta un intento de acceso; False si se ha superado el límite.

    El límite es común a todas las visitas (tras el proxy no hay una IP fiable)
    y se lleva por proceso.
    """
    ahora = time.time()
    with _intentos_lock:
        _intentos[:] = [t for t in _intentos if t > ahora - VENTANA_INTENTOS]
        if len(_intentos) >= MAX_INTENTOS:
            return False
        _intentos.append(ahora)
        return True


def requiere_admin(vista):
    @wraps(vista)
    def envoltorio(*args, **kwargs):
        if not _autorizado():
            return redirect(url_for('admin.entrar'))
        return vista(*args, **kwargs)
    return envoltorio


@admin_bp.after_request
def _cabeceras(respuesta):
    respuesta.headers['Cache-Control'] = 'no-store'
    respuesta.headers['X-Robots-Tag'] = 'noindex, nofollow'
    respuesta.headers['X-Frame-Options'] = 'DENY'
    respuesta.headers['X-Content-Type-Options'] = 'nosniff'
    respuesta.headers['Referrer-Policy'] = 'same-origin'
    respuesta.headers['Content-Security-Policy'] = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    return respuesta


@admin_bp.route('/entrar', methods=['GET', 'POST'])
def entrar():
    if request.method == 'GET':
        if _autorizado():
            return redirect(url_for('admin.panel'))
        return render_template('admin_entrar.html')

    if not _consumir_intento():
        return render_template(
            'admin_entrar.html',
            error='Demasiados intentos. Espera 15 minutos y vuelve a probar.'
        ), 429

    esperado = os.environ.get('ADMIN_SECRET', '')
    clave = request.form.get('clave', '')
    if not esperado or not hmac.compare_digest(clave.encode(), esperado.encode()):
        return render_template('admin_entrar.html',
                               error='La clave no es correcta.'), 401

    caduca = int(time.time()) + DURACION_SESION
    session['admin_caduca'] = caduca
    session['admin_firma'] = _firma(caduca)
    with _intentos_lock:
        _intentos.clear()
    return redirect(url_for('admin.panel'))


@admin_bp.route('/salir', methods=['POST'])
def salir():
    session.pop('admin_caduca', None)
    session.pop('admin_firma', None)
    return redirect(url_for('admin.entrar'))


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

def _fecha(valor: str):
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


def _leer_filtros(opciones: dict) -> dict:
    """Filtros de la URL. Lo que no es válido se ignora."""
    desde = _fecha(request.args.get('desde', ''))
    hasta = _fecha(request.args.get('hasta', ''))
    if desde and hasta and desde > hasta:
        desde, hasta = hasta, desde

    ccaa = request.args.get('ccaa', '')
    if ccaa not in current_app.config['CCAA_NOMBRES']:
        ccaa = None

    # Al cambiar de comunidad, el municipio anterior deja de tener sentido
    municipio = request.args.get('municipio', '')
    if not any(m['municipio'] == municipio and ccaa in (None, m['ccaa'])
               for m in opciones['municipios']):
        municipio = None

    year = request.args.get('year', type=int)
    if year not in opciones['years']:
        year = None

    return {'desde': desde, 'hasta': hasta, 'ccaa': ccaa,
            'municipio': municipio, 'year': year}


def _a_url(filtros: dict) -> dict:
    """Filtros activos como parámetros de URL."""
    return {k: str(v) for k, v in filtros.items() if v}


@admin_bp.route('')
@requiere_admin
def panel():
    nombres = current_app.config['CCAA_NOMBRES']
    opciones = get_opciones()
    filtros = _leer_filtros(opciones)

    hoy = datetime.now(ZONA_PANEL).date()
    resto = {k: v for k, v in filtros.items() if k not in ('desde', 'hasta')}
    periodos = []
    for texto, desde, hasta in (
        ('Últimos 7 días', hoy - timedelta(days=6), hoy),
        ('Últimos 30 días', hoy - timedelta(days=29), hoy),
        ('Este año', date(hoy.year, 1, 1), hoy),
        ('Todo', None, None),
    ):
        periodos.append({
            'texto': texto,
            'url': url_for('admin.panel',
                           **_a_url({**resto, 'desde': desde, 'hasta': hasta})),
            'activo': (filtros['desde'], filtros['hasta']) == (desde, hasta),
        })

    municipios = sorted({
        m['municipio'] for m in opciones['municipios']
        if filtros['ccaa'] in (None, m['ccaa'])
    })

    return render_template(
        'admin_panel.html',
        informe=get_informe(**filtros),
        filtros=filtros,
        periodos=periodos,
        ccaas=sorted(nombres.items(), key=lambda x: x[1]),
        nombres=nombres,
        municipios=municipios,
        years=opciones['years'],
        url_csv=url_for('admin.exportar', **_a_url(filtros)),
    )


def _celda(texto) -> str:
    """Evita que Excel interprete como fórmula un texto enviado desde fuera."""
    texto = str(texto)
    return f"'{texto}" if texto[:1] in ('=', '+', '-', '@', '\t', '\r') else texto


@admin_bp.route('/descargas.csv')
@requiere_admin
def exportar():
    """Detalle por comunidad, municipio y año, con los filtros del panel."""
    nombres = current_app.config['CCAA_NOMBRES']
    informe = get_informe(**_leer_filtros(get_opciones()))

    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=';')  # separador de Excel en español
    escritor.writerow(['Comunidad', 'Municipio', 'Año del calendario',
                       'Descargas', 'Calendarios generados'])
    for f in informe['detalle']:
        escritor.writerow([_celda(nombres.get(f['ccaa'], f['ccaa'])),
                           _celda(f['municipio']), f['year'],
                           f['descargas'], f['generados']])
    return Response(
        salida.getvalue().encode('utf-8-sig'), mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=descargas.csv'}
    )
