"""Tests del panel privado de descargas (/admin)"""

from datetime import date

import pytest

from web import admin, analytics
from web.app import app

CLAVE = 'clave-de-prueba'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(analytics, '_db_path', str(tmp_path / 'analytics.db'))
    monkeypatch.setenv('ADMIN_SECRET', CLAVE)
    admin._intentos.clear()
    analytics._init_db()

    conn = analytics._get_connection()
    conn.executemany(
        "INSERT INTO generations (timestamp, ccaa, municipio, year, session_id) VALUES (?,?,?,?,?)",
        [
            ('2026-11-10 10:00:00', 'canarias', 'Arona', 2026, 's1'),
            ('2026-12-01 10:00:00', 'canarias', 'Arona', 2027, 's2'),
            ('2026-12-05 10:00:00', 'madrid', 'Getafe', 2027, 's3'),
            ('2026-12-06 10:00:00', 'madrid', '=1+1', 2027, 's4'),
        ])
    conn.executemany(
        "INSERT INTO downloads (timestamp, session_id, format) VALUES (?,?,?)",
        [
            ('2026-11-10 10:05:00', 's1', 'pdf'),
            ('2026-12-01 10:05:00', 's2', 'pdf'),
            ('2026-12-01 10:06:00', 's2', 'xlsx'),
            ('2026-12-05 10:05:00', 's3', 'pdf'),
            ('2026-12-05 11:00:00', 'perdida', 'pdf'),
        ])
    conn.commit()
    conn.close()
    yield app.test_client()
    admin._intentos.clear()


@pytest.fixture
def dentro(client):
    assert client.post('/admin/entrar', data={'clave': CLAVE}).status_code == 302
    return client


def test_totales_sin_filtros(client):
    informe = analytics.get_informe()
    assert informe['total_descargas'] == 4
    assert informe['calendarios_descargados'] == 3
    assert informe['total_generados'] == 4
    assert informe['sin_identificar'] == 1
    assert informe['por_ccaa'][0] == {'ccaa': 'canarias', 'descargas': 3, 'generados': 2}


def test_filtros(client):
    assert analytics.get_informe(year=2027)['total_descargas'] == 3
    assert analytics.get_informe(ccaa='madrid')['total_descargas'] == 1
    assert analytics.get_informe(municipio='Arona', year=2026)['total_descargas'] == 1
    # Ambos días incluidos
    informe = analytics.get_informe(desde=date(2026, 12, 1), hasta=date(2026, 12, 5))
    assert informe['total_descargas'] == 3
    assert [p['total'] for p in informe['evolucion']['puntos']] == [2, 0, 0, 0, 1]


def test_dias_en_hora_canaria(client):
    """En verano, las 23:30 UTC ya son el día siguiente en Canarias."""
    conn = analytics._get_connection()
    conn.execute("INSERT INTO downloads (timestamp, session_id, format) "
                 "VALUES ('2026-07-01 23:30:00', 's1', 'pdf')")
    conn.commit()
    conn.close()
    dia_1, dia_2 = date(2026, 7, 1), date(2026, 7, 2)
    assert analytics.get_informe(desde=dia_1, hasta=dia_1)['total_descargas'] == 0
    informe = analytics.get_informe(desde=dia_2, hasta=dia_2)
    assert informe['evolucion']['puntos'] == [{'etiqueta': '02/07/2026', 'total': 1}]


def test_evolucion_por_mes_en_periodos_largos(client):
    evolucion = analytics.get_informe(desde=date(2026, 1, 1),
                                      hasta=date(2026, 12, 31))['evolucion']
    assert evolucion == {'unidad': 'mes', 'puntos': [
        {'etiqueta': '11/2026', 'total': 1}, {'etiqueta': '12/2026', 'total': 3}]}


@pytest.mark.parametrize('ruta', ['/admin', '/admin/descargas.csv'])
def test_sin_acceso_redirige(client, ruta):
    respuesta = client.get(ruta)
    assert respuesta.status_code == 302
    assert respuesta.location.endswith('/admin/entrar')


def test_clave_incorrecta_y_limite(client):
    for _ in range(admin.MAX_INTENTOS):
        assert client.post('/admin/entrar', data={'clave': 'mal'}).status_code == 401
    # Superado el límite, ni la clave buena entra
    assert client.post('/admin/entrar', data={'clave': CLAVE}).status_code == 429


def test_sin_secreto_configurado_no_se_entra(client, monkeypatch):
    monkeypatch.delenv('ADMIN_SECRET')
    assert client.post('/admin/entrar', data={'clave': ''}).status_code == 401


def test_cambiar_la_clave_cierra_la_sesion(dentro, monkeypatch):
    assert dentro.get('/admin').status_code == 200
    monkeypatch.setenv('ADMIN_SECRET', 'otra')
    assert dentro.get('/admin').status_code == 302


def test_salir(dentro):
    dentro.post('/admin/salir')
    assert dentro.get('/admin').status_code == 302


def test_panel_filtra_y_descarta_valores_invalidos(dentro):
    html = dentro.get('/admin?ccaa=canarias&municipio=Getafe&desde=no&year=x').get_data(as_text=True)
    assert 'Arona' in html
    assert 'Getafe' not in html


def test_panel_sin_resultados(dentro):
    respuesta = dentro.get('/admin?desde=2020-01-01&hasta=2020-01-31')
    assert 'No hay calendarios con estos filtros' in respuesta.get_data(as_text=True)


def test_csv(dentro):
    respuesta = dentro.get('/admin/descargas.csv?year=2027')
    lineas = respuesta.data.decode('utf-8-sig').splitlines()
    assert lineas[1] == 'Canarias;Arona;2027;2;1'
    assert not any(';2026;' in linea for linea in lineas)
    assert any(";'=1+1;" in linea for linea in lineas)
