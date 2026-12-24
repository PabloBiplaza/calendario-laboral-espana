"""
Módulo de analytics interno para el Calendario Laboral.

Registra generaciones de calendario y descargas en SQLite.
Diseñado para ser best-effort: un error aquí NUNCA rompe la app.

Uso:
    from web.analytics import log_generation, log_download, get_stats

    log_generation(ccaa, municipio, year, session_id, request)
    log_download(session_id, 'pdf', has_empresa=True)
    stats = get_stats()
"""

import os
import sqlite3
import hashlib
import threading
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


# ---------------------------------------------------------------------------
# Database path (con fallbacks)
# ---------------------------------------------------------------------------

def _get_db_path() -> str:
    """
    Determina dónde guardar la base de datos SQLite.

    Orden de prioridad:
    1. ANALYTICS_DB_PATH env var (Railway Volume)
    2. /data/ si existe y es escribible (Railway Volume convencional)
    3. web/data/analytics.db (desarrollo local)
    4. :memory: (último recurso)
    """
    # 1. Variable de entorno explícita
    env_path = os.environ.get('ANALYTICS_DB_PATH')
    if env_path:
        # Asegurar que el directorio padre existe
        parent = Path(env_path).parent
        if parent.exists() and os.access(str(parent), os.W_OK):
            return env_path

    # 2. Railway Volume convencional
    railway_volume = Path('/data')
    if railway_volume.exists() and os.access(str(railway_volume), os.W_OK):
        return str(railway_volume / 'analytics.db')

    # 3. Desarrollo local
    local_dir = Path(__file__).parent / 'data'
    try:
        local_dir.mkdir(exist_ok=True)
        return str(local_dir / 'analytics.db')
    except OSError:
        pass

    # 4. In-memory (datos efímeros, pero la app no falla)
    return ':memory:'


# ---------------------------------------------------------------------------
# Inicialización
# ---------------------------------------------------------------------------

_db_path = _get_db_path()
_db_lock = threading.Lock()

print(f"[analytics] Database: {_db_path}")


def _get_connection() -> sqlite3.Connection:
    """Abre una conexión nueva con configuración óptima."""
    conn = sqlite3.connect(_db_path, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _init_db():
    """Crea tablas e índices si no existen."""
    conn = _get_connection()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS generations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now')),
                ccaa TEXT NOT NULL,
                municipio TEXT NOT NULL,
                year INTEGER NOT NULL,
                ip_hash TEXT,
                user_agent TEXT,
                session_id TEXT
            );

            CREATE TABLE IF NOT EXISTS downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now')),
                session_id TEXT NOT NULL,
                format TEXT NOT NULL,
                has_empresa INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_gen_timestamp ON generations(timestamp);
            CREATE INDEX IF NOT EXISTS idx_gen_ccaa ON generations(ccaa);
            CREATE INDEX IF NOT EXISTS idx_dl_timestamp ON downloads(timestamp);
            CREATE INDEX IF NOT EXISTS idx_dl_format ON downloads(format);
            CREATE INDEX IF NOT EXISTS idx_gen_session ON generations(session_id);
        """)
        conn.commit()
    finally:
        conn.close()


# Inicializar al importar el módulo
try:
    _init_db()
except Exception as e:
    print(f"[analytics] Error inicializando DB: {e}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hash_ip(ip: str) -> str:
    """Hash de IP con salt. Devuelve 16 chars hex, nunca la IP real."""
    salt = os.environ.get('IP_HASH_SALT', 'calendario-laboral-default-salt')
    return hashlib.sha256(f"{salt}:{ip}".encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# API pública: logging
# ---------------------------------------------------------------------------

def log_generation(ccaa: str, municipio: str, year: int,
                   session_id: str, request) -> None:
    """
    Registra una generación de calendario.
    Llamar desde la ruta /generar tras crear la sesión.
    """
    try:
        ip_hash = _hash_ip(request.remote_addr or '0.0.0.0')
        user_agent = (request.headers.get('User-Agent', '') or '')[:500]

        with _db_lock:
            conn = _get_connection()
            try:
                conn.execute(
                    """INSERT INTO generations
                       (ccaa, municipio, year, ip_hash, user_agent, session_id)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (ccaa, municipio, year, ip_hash, user_agent, session_id)
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        print(f"[analytics] Error logging generation: {e}")


def log_download(session_id: str, format: str,
                 has_empresa: bool = False) -> None:
    """
    Registra una descarga (PDF, CSV o XLSX).
    Llamar desde las rutas /download, /download-csv y /download-xlsx.
    """
    try:
        with _db_lock:
            conn = _get_connection()
            try:
                conn.execute(
                    """INSERT INTO downloads
                       (session_id, format, has_empresa)
                       VALUES (?, ?, ?)""",
                    (session_id, format, 1 if has_empresa else 0)
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        print(f"[analytics] Error logging download: {e}")


# ---------------------------------------------------------------------------
# API pública: consultas
# ---------------------------------------------------------------------------

def get_stats() -> dict:
    """
    Devuelve estadísticas agregadas para el endpoint /admin/stats.

    Returns:
        dict con totales, rankings, tendencias diarias, conversión, etc.
    """
    conn = _get_connection()
    try:
        stats = {}

        # --- Totales ---
        stats['total_generations'] = conn.execute(
            "SELECT COUNT(*) FROM generations"
        ).fetchone()[0]

        stats['total_downloads'] = conn.execute(
            "SELECT COUNT(*) FROM downloads"
        ).fetchone()[0]

        # --- Top CCAA ---
        stats['by_ccaa'] = [dict(r) for r in conn.execute(
            """SELECT ccaa, COUNT(*) as count
               FROM generations
               GROUP BY ccaa
               ORDER BY count DESC
               LIMIT 10"""
        ).fetchall()]

        # --- Descargas por formato ---
        stats['by_format'] = [dict(r) for r in conn.execute(
            """SELECT format, COUNT(*) as count
               FROM downloads
               GROUP BY format
               ORDER BY count DESC"""
        ).fetchall()]

        # --- Últimos 7 días: generaciones ---
        stats['daily_generations'] = [dict(r) for r in conn.execute(
            """SELECT DATE(timestamp) as day, COUNT(*) as count
               FROM generations
               WHERE timestamp >= datetime('now', '-7 days')
               GROUP BY day
               ORDER BY day"""
        ).fetchall()]

        # --- Últimos 7 días: descargas ---
        stats['daily_downloads'] = [dict(r) for r in conn.execute(
            """SELECT DATE(timestamp) as day, COUNT(*) as count
               FROM downloads
               WHERE timestamp >= datetime('now', '-7 days')
               GROUP BY day
               ORDER BY day"""
        ).fetchall()]

        # --- Top 10 municipios ---
        stats['top_municipios'] = [dict(r) for r in conn.execute(
            """SELECT municipio, ccaa, COUNT(*) as count
               FROM generations
               GROUP BY municipio, ccaa
               ORDER BY count DESC
               LIMIT 10"""
        ).fetchall()]

        # --- Visitantes únicos (30 días) ---
        stats['unique_visitors_30d'] = conn.execute(
            """SELECT COUNT(DISTINCT ip_hash)
               FROM generations
               WHERE timestamp >= datetime('now', '-30 days')"""
        ).fetchone()[0]

        # --- Tasa de conversión ---
        if stats['total_generations'] > 0:
            stats['conversion_rate'] = round(
                stats['total_downloads'] / stats['total_generations'] * 100, 1
            )
        else:
            stats['conversion_rate'] = 0

        # --- Últimas 10 generaciones ---
        stats['recent'] = [dict(r) for r in conn.execute(
            """SELECT timestamp, ccaa, municipio, year
               FROM generations
               ORDER BY id DESC
               LIMIT 10"""
        ).fetchall()]

        # --- Info ---
        stats['db_path'] = _db_path

        return stats

    finally:
        conn.close()


# ---------------------------------------------------------------------------
# API pública: informe con filtros (panel /admin)
# ---------------------------------------------------------------------------

# Los timestamps se guardan en UTC; el panel trabaja en días de Canarias
ZONA_PANEL = ZoneInfo('Atlantic/Canary')

# Hasta este número de días la evolución se muestra por día; si no, por mes
MAX_DIAS_DETALLE = 62


def _a_utc(dia: date) -> str:
    """Medianoche local del día indicado, en el formato UTC de la base."""
    local = datetime.combine(dia, time.min, tzinfo=ZONA_PANEL)
    return local.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def _dia_local(timestamp: str) -> date:
    """Día local de un timestamp UTC de la base."""
    utc = datetime.strptime(timestamp, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    return utc.astimezone(ZONA_PANEL).date()


def _where(alias: str, desde, hasta, ccaa, municipio, year) -> tuple:
    """Cláusula WHERE parametrizada. `alias` es la tabla que aporta la fecha."""
    condiciones, params = ['1 = 1'], []
    if desde:
        condiciones.append(f'{alias}.timestamp >= ?')
        params.append(_a_utc(desde))
    if hasta:
        condiciones.append(f'{alias}.timestamp < ?')
        params.append(_a_utc(hasta + timedelta(days=1)))
    for columna, valor in (('ccaa', ccaa), ('municipio', municipio), ('year', year)):
        if valor:
            condiciones.append(f'g.{columna} = ?')
            params.append(valor)
    return ' AND '.join(condiciones), params


def _evolucion(dias: Counter, desde, hasta) -> dict:
    """Serie temporal continua (con ceros), por día o por mes."""
    if not dias:
        return {'unidad': 'día', 'puntos': []}
    inicio = desde or min(dias)
    fin = hasta or max(dias)

    if (fin - inicio).days < MAX_DIAS_DETALLE:
        puntos = []
        for n in range((fin - inicio).days + 1):
            dia = inicio + timedelta(days=n)
            puntos.append({'etiqueta': dia.strftime('%d/%m/%Y'), 'total': dias[dia]})
        return {'unidad': 'día', 'puntos': puntos}

    # Por mes: se recorta a los meses con datos para no dibujar años vacíos
    inicio, fin = min(dias), max(dias)
    meses = Counter()
    for dia, total in dias.items():
        meses[(dia.year, dia.month)] += total
    puntos = []
    anio, mes = inicio.year, inicio.month
    while (anio, mes) <= (fin.year, fin.month):
        puntos.append({'etiqueta': f'{mes:02d}/{anio}', 'total': meses[(anio, mes)]})
        anio, mes = (anio + 1, 1) if mes == 12 else (anio, mes + 1)
    return {'unidad': 'mes', 'puntos': puntos}


def get_opciones() -> dict:
    """Valores presentes en el registro, para los desplegables del panel."""
    conn = _get_connection()
    try:
        return {
            'municipios': [dict(r) for r in conn.execute(
                "SELECT DISTINCT ccaa, municipio FROM generations ORDER BY municipio"
            )],
            'years': [r[0] for r in conn.execute(
                "SELECT DISTINCT year FROM generations ORDER BY year DESC"
            )],
        }
    finally:
        conn.close()


def get_informe(desde: date = None, hasta: date = None, ccaa: str = None,
                municipio: str = None, year: int = None) -> dict:
    """
    Descargas y calendarios generados, con filtros opcionales.

    `desde` y `hasta` son días de Canarias, ambos incluidos, y se aplican a la
    fecha de la descarga (o de la generación). `year` es el año del calendario.
    No devuelve ningún dato de quién generó o descargó.
    """
    filtros = (desde, hasta, ccaa, municipio, year)
    conn = _get_connection()
    try:
        where, params = _where('d', *filtros)
        descargas = conn.execute(
            f"""SELECT d.timestamp, d.format, d.session_id,
                       g.ccaa, g.municipio, g.year
                FROM downloads d
                JOIN generations g ON g.session_id = d.session_id
                WHERE {where}""", params
        ).fetchall()

        where, params = _where('g', *filtros)
        generados = conn.execute(
            f"SELECT g.ccaa, g.municipio, g.year FROM generations g WHERE {where}",
            params
        ).fetchall()

        # Descargas sin generación registrada: no se sabe de qué municipio son
        where, params = _where('d', desde, hasta, None, None, None)
        sin_identificar = conn.execute(
            f"""SELECT COUNT(*) FROM downloads d
                WHERE {where} AND NOT EXISTS (
                    SELECT 1 FROM generations g WHERE g.session_id = d.session_id
                )""", params
        ).fetchone()[0]
    finally:
        conn.close()

    def agrupar(*columnas):
        n_desc = Counter(tuple(r[c] for c in columnas) for r in descargas)
        n_gen = Counter(tuple(r[c] for c in columnas) for r in generados)
        filas = [
            {**dict(zip(columnas, clave)),
             'descargas': n_desc[clave], 'generados': n_gen[clave]}
            for clave in n_desc.keys() | n_gen.keys()
        ]
        filas.sort(key=lambda f: (-f['descargas'], -f['generados'],
                                  *(str(f[c]) for c in columnas)))
        return filas

    return {
        'total_descargas': len(descargas),
        'calendarios_descargados': len({r['session_id'] for r in descargas}),
        'total_generados': len(generados),
        'sin_identificar': sin_identificar,
        'por_formato': Counter(r['format'] for r in descargas).most_common(),
        'por_ccaa': agrupar('ccaa'),
        'por_municipio': agrupar('ccaa', 'municipio'),
        'por_year': sorted(agrupar('year'), key=lambda f: -f['year']),
        'detalle': agrupar('ccaa', 'municipio', 'year'),
        'evolucion': _evolucion(
            Counter(_dia_local(r['timestamp']) for r in descargas), desde, hasta
        ),
    }
