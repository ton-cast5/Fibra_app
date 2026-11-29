"""TONYLEX Cliente — portal del abonado (deploy Vercel aparte, misma BD)."""
from __future__ import annotations

import os
import re
import secrets
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO
from urllib.parse import quote, quote_plus

import requests
from dotenv import load_dotenv
from flask import (
    Flask, flash, g, jsonify, redirect, render_template, request, session, url_for,
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from sqlalchemy.pool import NullPool
from werkzeug.utils import secure_filename

from phone_utils import enmascarar_telefono, es_e164, nombre_norm, normalizar_e164
from portal_constants import (
    BUCKET_COMPROBANTES,
    BUCKET_REPORTE_FOTOS,
    COMPROBANTE_MIMES,
    FOTO_REPORTE_MIMES,
    MAX_COMPROBANTE_BYTES,
    MAX_FOTO_REPORTE_BYTES,
    PAGO_ESTADOS,
    REPORTE_CATEGORIAS,
    REPORTE_ESTADOS,
)

_BASED = os.path.abspath(os.path.dirname(__file__))
_PARENT = os.path.abspath(os.path.join(_BASED, '..'))
if os.getenv('VERCEL') != '1':
    load_dotenv(os.path.join(_BASED, '.env'), override=True)
    load_dotenv(os.path.join(_PARENT, '.env'), override=False)

app = Flask(
    __name__,
    root_path=_BASED,
    template_folder=os.path.join(_BASED, 'templates'),
    static_folder=os.path.join(_BASED, 'static'),
)
EN_PRODUCCION = os.getenv('VERCEL') == '1'
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY') or secrets.token_hex(32)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = EN_PRODUCCION
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=12)
app.config['MAX_CONTENT_LENGTH'] = MAX_COMPROBANTE_BYTES + (512 * 1024)

SUPABASE_URL = (os.getenv('SUPABASE_URL') or '').rstrip('/')
SUPABASE_ANON_KEY = os.getenv('SUPABASE_ANON_KEY') or ''
SUPABASE_SERVICE_ROLE_KEY = os.getenv('SUPABASE_SERVICE_ROLE_KEY') or ''
STORAGE_URL = f'{SUPABASE_URL}/storage/v1' if SUPABASE_URL else ''


def _resolve_database_url():
    placeholders = ('[YOUR-PASSWORD]', 'TU_PASSWORD', '[TU_PASSWORD]')
    database_url = (os.getenv('DATABASE_URL') or '').strip()
    if database_url and not any(p in database_url for p in placeholders):
        if database_url.startswith('postgres://'):
            database_url = database_url.replace('postgres://', 'postgresql://', 1)
        return database_url
    password = (os.getenv('DB_PASSWORD') or '').strip()
    if not password:
        return None
    project_ref = 'ckzkznyaajmqwrjdlcld'
    if SUPABASE_URL and 'supabase.co' in SUPABASE_URL:
        try:
            project_ref = SUPABASE_URL.split('//', 1)[1].split('.', 1)[0]
        except Exception:
            pass
    host = os.getenv('DB_POOLER_HOST', 'aws-1-us-west-2.pooler.supabase.com')
    port = os.getenv('DB_POOLER_PORT', '6543')
    user = os.getenv('DB_POOLER_USER', f'postgres.{project_ref}')
    return (
        f'postgresql://{user}:{quote_plus(password)}@{host}:{port}/postgres'
    )


DATABASE_URL = _resolve_database_url()
_db_error = None if DATABASE_URL else 'Falta DATABASE_URL o DB_PASSWORD'

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL or 'sqlite:///:memory:'
if DATABASE_URL:
    if EN_PRODUCCION:
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            'poolclass': NullPool,
            'connect_args': {'sslmode': 'require'},
        }
    else:
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            'pool_size': 5,
            'connect_args': {'sslmode': 'require'},
        }

db = SQLAlchemy(app)

OTP_COOLDOWN_SEC = 60
OTP_MAX_PER_HOUR = 5
OTP_WINDOW = timedelta(hours=1)


class Cliente(db.Model):
    __tablename__ = 'cliente'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    direccion = db.Column(db.Text, nullable=False)
    plan = db.Column(db.String(100))
    contacto = db.Column(db.String(150))
    servicio = db.Column(db.String(100))
    activo = db.Column(db.Boolean, default=True)
    portal_habilitado = db.Column(db.Boolean, default=False)


class MedioPago(db.Model):
    __tablename__ = 'medio_pago'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    activo = db.Column(db.Boolean, default=True)
    orden = db.Column(db.Integer, default=100)


class ReporteSolicitud(db.Model):
    __tablename__ = 'reporte_solicitud'
    id = db.Column(db.String(36), primary_key=True)
    folio = db.Column(db.String(32), nullable=False)
    cliente_id = db.Column(db.Integer, nullable=False)
    categoria = db.Column(db.String(64), nullable=False)
    descripcion = db.Column(db.Text, nullable=False)
    foto_path = db.Column(db.Text)
    estado = db.Column(db.String(32), nullable=False, default='recibido')
    creado_en = db.Column(db.DateTime(timezone=True))
    actualizado_en = db.Column(db.DateTime(timezone=True))
    idempotency_key = db.Column(db.String(64), nullable=False)

    @property
    def categoria_etiqueta(self):
        return REPORTE_CATEGORIAS.get(self.categoria, self.categoria)

    @property
    def estado_etiqueta(self):
        return REPORTE_ESTADOS.get(self.estado, self.estado)


class PagoSolicitud(db.Model):
    __tablename__ = 'pago_solicitud'
    id = db.Column(db.String(36), primary_key=True)
    folio = db.Column(db.String(32), nullable=False)
    cliente_id = db.Column(db.Integer, nullable=False)
    medio_pago_id = db.Column(db.Integer, nullable=False)
    fecha_pago = db.Column(db.Date, nullable=False)
    comprobante_path = db.Column(db.Text, nullable=False)
    mime = db.Column(db.String(120))
    estado = db.Column(db.String(32), nullable=False)
    motivo_rechazo = db.Column(db.Text)
    creado_en = db.Column(db.DateTime(timezone=True))
    idempotency_key = db.Column(db.String(64), nullable=False)

    @property
    def estado_etiqueta(self):
        return PAGO_ESTADOS.get(self.estado, self.estado)


def _client_ip():
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or '0.0.0.0'


def _rate_allow(clave: str, max_count: int = OTP_MAX_PER_HOUR) -> bool:
    desde = datetime.utcnow() - OTP_WINDOW
    try:
        db.session.execute(
            text('DELETE FROM portal_otp_rate WHERE creado_en < :desde'),
            {'desde': desde},
        )
        count = db.session.execute(
            text(
                'SELECT COUNT(*) FROM portal_otp_rate '
                'WHERE clave = :clave AND creado_en >= :desde'
            ),
            {'clave': clave, 'desde': desde},
        ).scalar() or 0
        if count >= max_count:
            db.session.commit()
            return False
        db.session.execute(
            text('INSERT INTO portal_otp_rate (clave) VALUES (:clave)'),
            {'clave': clave},
        )
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


def _supabase_headers(service=False, user_jwt=None):
    key = SUPABASE_SERVICE_ROLE_KEY if service else (user_jwt and SUPABASE_ANON_KEY) or SUPABASE_ANON_KEY
    token = SUPABASE_SERVICE_ROLE_KEY if service else (user_jwt or SUPABASE_ANON_KEY)
    return {
        'apikey': key if not service else SUPABASE_SERVICE_ROLE_KEY,
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
    }


def _enviar_otp_sms(phone: str):
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        return False, 'Supabase Auth no configurado'
    url = f'{SUPABASE_URL}/auth/v1/otp'
    try:
        resp = requests.post(
            url,
            headers=_supabase_headers(service=False),
            json={'phone': phone},
            timeout=30,
        )
    except requests.RequestException as exc:
        return False, str(exc)
    if resp.status_code in (200, 201):
        return True, None
    detail = resp.text
    try:
        detail = resp.json().get('msg') or resp.json().get('error_description') or detail
    except Exception:
        pass
    return False, f'No se pudo enviar OTP ({resp.status_code}): {detail}'


def _verificar_otp_sms(phone: str, token: str):
    url = f'{SUPABASE_URL}/auth/v1/verify'
    try:
        resp = requests.post(
            url,
            headers=_supabase_headers(service=False),
            json={'phone': phone, 'token': token, 'type': 'sms'},
            timeout=30,
        )
    except requests.RequestException as exc:
        return None, str(exc)
    if resp.status_code not in (200, 201):
        detail = resp.text
        try:
            detail = resp.json().get('msg') or detail
        except Exception:
            pass
        return None, detail
    data = resp.json()
    return data, None


def _vincular_auth(cliente_id: int, auth_user_id: str):
    db.session.execute(
        text('SELECT public.vincular_cliente_auth(:cid, CAST(:uid AS uuid))'),
        {'cid': cliente_id, 'uid': auth_user_id},
    )
    db.session.commit()


def _storage_upload(bucket: str, object_path: str, file_bytes: bytes, content_type: str, user_jwt: str):
    headers = {
        'Authorization': f'Bearer {user_jwt}',
        'apikey': SUPABASE_ANON_KEY,
        'Content-Type': content_type,
        'x-upsert': 'false',
    }
    url = f'{STORAGE_URL}/object/{bucket}/{quote(object_path, safe="/")}'
    try:
        resp = requests.post(url, headers=headers, data=file_bytes, timeout=120)
    except requests.RequestException as exc:
        return False, str(exc)
    if resp.status_code in (200, 201):
        return True, None
    # fallback service role if RLS path mismatch during first link
    if SUPABASE_SERVICE_ROLE_KEY and resp.status_code in (400, 401, 403):
        headers = {
            'Authorization': f'Bearer {SUPABASE_SERVICE_ROLE_KEY}',
            'apikey': SUPABASE_SERVICE_ROLE_KEY,
            'Content-Type': content_type,
            'x-upsert': 'false',
        }
        try:
            resp2 = requests.post(url, headers=headers, data=file_bytes, timeout=120)
        except requests.RequestException as exc:
            return False, str(exc)
        if resp2.status_code in (200, 201):
            return True, None
        return False, resp2.text
    return False, resp.text


def _folio(prefix: str) -> str:
    stamp = datetime.utcnow().strftime('%y%m%d')
    return f'{prefix}-{stamp}-{secrets.token_hex(3).upper()}'


def login_requerido(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get('cliente_id') or not session.get('access_token'):
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapper


@app.before_request
def _cargar_cliente():
    g.cliente = None
    if _db_error and request.endpoint not in ('health', 'static'):
        return (
            '<h1>TONYLEX Cliente</h1><p>Configuración incompleta: '
            f'{_db_error}</p>'
        ), 503
    cid = session.get('cliente_id')
    if cid:
        g.cliente = db.session.get(Cliente, cid)


@app.context_processor
def _inject():
    return {
        'cliente_actual': g.get('cliente'),
        'categorias': REPORTE_CATEGORIAS,
        'estados_reporte': REPORTE_ESTADOS,
        'estados_pago': PAGO_ESTADOS,
    }


@app.route('/health')
def health():
    return jsonify({'status': 'ok', 'app': 'tonylex-cliente'})


@app.route('/')
def root():
    if session.get('cliente_id'):
        return redirect(url_for('inicio'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('cliente_id'):
        return redirect(url_for('inicio'))
    if request.method == 'GET':
        return render_template('login.html')

    nombre = (request.form.get('nombre') or '').strip()
    if len(nombre) < 5:
        flash('Escribe el nombre completo del titular del servicio.', 'danger')
        return render_template('login.html')

    if not _rate_allow(f'ip:{_client_ip()}', max_count=20):
        flash('Demasiados intentos. Espera un momento e inténtalo de nuevo.', 'danger')
        return render_template('login.html')

    norm = nombre_norm(nombre)
    matches = []
    for c in Cliente.query.filter_by(activo=True, portal_habilitado=True).all():
        if nombre_norm(c.nombre) == norm and es_e164(c.contacto):
            matches.append(c)

    # Respuesta genérica anti-enumeración
    if len(matches) != 1:
        flash(
            'No pudimos iniciar el acceso con esos datos. '
            'Verifica el nombre o contacta a soporte TONYLEX.',
            'danger',
        )
        return render_template('login.html')

    cliente = matches[0]
    if not _rate_allow(f'cliente:{cliente.id}', max_count=OTP_MAX_PER_HOUR):
        flash('Límite de códigos OTP alcanzado. Intenta más tarde.', 'danger')
        return render_template('login.html')

    last = session.get('otp_sent_at')
    if last and (datetime.utcnow().timestamp() - float(last)) < OTP_COOLDOWN_SEC:
        flash('Espera un minuto antes de solicitar otro código.', 'danger')
        return render_template('otp.html', mascara=enmascarar_telefono(cliente.contacto))

    ok, err = _enviar_otp_sms(cliente.contacto)
    if not ok:
        flash(
            'No se pudo enviar el código SMS. '
            'Revisa la configuración del proveedor o intenta más tarde.',
            'danger',
        )
        app.logger.warning('OTP send failed: %s', err)
        return render_template('login.html')

    session['otp_cliente_id'] = cliente.id
    session['otp_phone'] = cliente.contacto
    session['otp_sent_at'] = datetime.utcnow().timestamp()
    session['otp_challenge'] = secrets.token_urlsafe(16)
    flash(f'Código enviado a {enmascarar_telefono(cliente.contacto)}.', 'success')
    return redirect(url_for('otp'))


@app.route('/otp', methods=['GET', 'POST'])
def otp():
    if not session.get('otp_cliente_id') or not session.get('otp_phone'):
        return redirect(url_for('login'))
    mascara = enmascarar_telefono(session.get('otp_phone'))
    if request.method == 'GET':
        return render_template('otp.html', mascara=mascara)

    codigo = re.sub(r'\D', '', request.form.get('codigo') or '')
    if len(codigo) < 6:
        flash('Ingresa el código de 6 dígitos.', 'danger')
        return render_template('otp.html', mascara=mascara)

    if not _rate_allow(f'verify:{_client_ip()}', max_count=30):
        flash('Demasiados intentos de verificación.', 'danger')
        return render_template('otp.html', mascara=mascara)

    data, err = _verificar_otp_sms(session['otp_phone'], codigo)
    if not data:
        flash('Código inválido o expirado. Solicita uno nuevo desde Iniciar sesión.', 'danger')
        app.logger.warning('OTP verify failed: %s', err)
        return render_template('otp.html', mascara=mascara)

    user = data.get('user') or {}
    auth_uid = user.get('id')
    access = (data.get('access_token') or (data.get('session') or {}).get('access_token'))
    if not auth_uid or not access:
        flash('No se pudo crear la sesión. Intenta de nuevo.', 'danger')
        return render_template('otp.html', mascara=mascara)

    cliente_id = int(session['otp_cliente_id'])
    try:
        _vincular_auth(cliente_id, auth_uid)
    except Exception as exc:
        db.session.rollback()
        flash('No se pudo vincular la cuenta. Contacta a soporte.', 'danger')
        app.logger.exception('vincular_cliente_auth: %s', exc)
        return render_template('otp.html', mascara=mascara)

    session.clear()
    session.permanent = True
    session['cliente_id'] = cliente_id
    session['auth_user_id'] = auth_uid
    session['access_token'] = access
    return redirect(url_for('inicio'))


@app.route('/logout', methods=['POST', 'GET'])
def logout():
    session.clear()
    flash('Sesión cerrada.', 'success')
    return redirect(url_for('login'))


@app.route('/inicio')
@login_requerido
def inicio():
    c = g.cliente
    reportes = (
        ReporteSolicitud.query.filter_by(cliente_id=c.id)
        .order_by(ReporteSolicitud.creado_en.desc())
        .limit(5)
        .all()
    )
    pagos = (
        PagoSolicitud.query.filter_by(cliente_id=c.id)
        .order_by(PagoSolicitud.creado_en.desc())
        .limit(5)
        .all()
    )
    return render_template('inicio.html', reportes=reportes, pagos=pagos)


@app.route('/mi-servicio')
@login_requerido
def mi_servicio():
    return render_template('mi_servicio.html')


@app.route('/reportes', methods=['GET', 'POST'])
@login_requerido
def reportes():
    c = g.cliente
    if request.method == 'POST':
        return _crear_reporte(c)

    lista = (
        ReporteSolicitud.query.filter_by(cliente_id=c.id)
        .order_by(ReporteSolicitud.creado_en.desc())
        .limit(50)
        .all()
    )
    return render_template('reportes.html', reportes=lista)


def _crear_reporte(cliente: Cliente):
    categoria = (request.form.get('categoria') or '').strip()
    descripcion = (request.form.get('descripcion') or '').strip()
    idem = (request.form.get('idempotency_key') or '').strip() or secrets.token_urlsafe(12)

    if categoria not in REPORTE_CATEGORIAS:
        flash('Categoría no válida.', 'danger')
        return redirect(url_for('reportes'))
    if len(descripcion) < 10:
        flash('Describe el problema con más detalle.', 'danger')
        return redirect(url_for('reportes'))

    existente = ReporteSolicitud.query.filter_by(
        cliente_id=cliente.id, idempotency_key=idem
    ).first()
    if existente:
        flash(f'Reporte ya registrado: {existente.folio} ({existente.estado_etiqueta}).', 'success')
        return redirect(url_for('reportes'))

    foto_path = None
    archivo = request.files.get('foto')
    if archivo and archivo.filename:
        raw = archivo.read()
        mime = archivo.mimetype or ''
        if mime not in FOTO_REPORTE_MIMES or len(raw) > MAX_FOTO_REPORTE_BYTES:
            flash('Fotografía inválida (tipo o tamaño).', 'danger')
            return redirect(url_for('reportes'))
        ext = secure_filename(archivo.filename).rsplit('.', 1)[-1].lower()
        foto_path = f'{cliente.id}/{uuid.uuid4().hex}.{ext}'
        ok, err = _storage_upload(
            BUCKET_REPORTE_FOTOS, foto_path, raw, mime, session.get('access_token')
        )
        if not ok:
            flash('No se pudo subir la fotografía. El reporte no se envió. Reintenta.', 'danger')
            app.logger.warning('foto upload: %s', err)
            return redirect(url_for('reportes'))

    reporte_id = str(uuid.uuid4())
    folio = _folio('REP')
    try:
        db.session.execute(
            text(
                'INSERT INTO reporte_solicitud '
                '(id, folio, cliente_id, categoria, descripcion, foto_path, estado, '
                ' creado_en, actualizado_en, idempotency_key) '
                'VALUES (:id, :folio, :cid, :cat, :desc, :foto, :est, now(), now(), :idem)'
            ),
            {
                'id': reporte_id,
                'folio': folio,
                'cid': cliente.id,
                'cat': categoria,
                'desc': descripcion,
                'foto': foto_path,
                'est': 'recibido',
                'idem': idem,
            },
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        flash('El reporte no fue recibido. Revisa tu conexión e intenta de nuevo.', 'danger')
        app.logger.exception('reporte insert: %s', exc)
        return redirect(url_for('reportes'))

    flash(f'Reporte recibido: {folio} · Estado: Recibido', 'success')
    return redirect(url_for('reportes'))


@app.route('/pagos', methods=['GET', 'POST'])
@login_requerido
def pagos():
    c = g.cliente
    medios = (
        MedioPago.query.filter_by(activo=True)
        .order_by(MedioPago.orden.asc(), MedioPago.id.asc())
        .all()
    )
    if request.method == 'POST':
        return _crear_pago(c, medios)

    lista = (
        PagoSolicitud.query
        .filter_by(cliente_id=c.id)
        .order_by(PagoSolicitud.creado_en.desc())
        .limit(50)
        .all()
    )
    medios_map = {m.id: m for m in MedioPago.query.all()}
    for p in lista:
        p.medio = medios_map.get(p.medio_pago_id)
    return render_template(
        'pagos.html',
        pagos=lista,
        medios=medios,
        fecha_hoy=date.today().isoformat(),
    )


def _crear_pago(cliente: Cliente, medios):
    medio_id = request.form.get('medio_pago_id', type=int)
    idem = (request.form.get('idempotency_key') or '').strip() or secrets.token_urlsafe(12)
    medios_ids = {m.id for m in medios}
    if medio_id not in medios_ids:
        flash('Selecciona un medio de pago válido.', 'danger')
        return redirect(url_for('pagos'))

    existente = PagoSolicitud.query.filter_by(
        cliente_id=cliente.id, idempotency_key=idem
    ).first()
    if existente:
        flash(f'Solicitud ya registrada: {existente.folio}.', 'success')
        return redirect(url_for('pagos'))

    archivo = request.files.get('comprobante')
    if not archivo or not archivo.filename:
        flash('Adjunta el comprobante.', 'danger')
        return redirect(url_for('pagos'))
    raw = archivo.read()
    mime = archivo.mimetype or ''
    if mime not in COMPROBANTE_MIMES or len(raw) > MAX_COMPROBANTE_BYTES:
        flash('Comprobante inválido (JPG/PNG/PDF, máx 10 MB).', 'danger')
        return redirect(url_for('pagos'))

    ext = secure_filename(archivo.filename).rsplit('.', 1)[-1].lower()
    if ext == 'jpeg':
        ext = 'jpg'
    path = f'{cliente.id}/{uuid.uuid4().hex}.{ext}'
    ok, err = _storage_upload(
        BUCKET_COMPROBANTES, path, raw, mime, session.get('access_token')
    )
    if not ok:
        flash('No se pudo subir el comprobante. La solicitud no se envió. Reintenta.', 'danger')
        app.logger.warning('comprobante upload: %s', err)
        return redirect(url_for('pagos'))

    pago_id = str(uuid.uuid4())
    folio = _folio('PAG')
    try:
        db.session.execute(
            text(
                'INSERT INTO pago_solicitud '
                '(id, folio, cliente_id, medio_pago_id, fecha_pago, comprobante_path, mime, '
                ' estado, creado_en, actualizado_en, idempotency_key) '
                'VALUES (:id, :folio, :cid, :medio, CURRENT_DATE, :path, :mime, '
                " 'pendiente_revision', now(), now(), :idem)"
            ),
            {
                'id': pago_id,
                'folio': folio,
                'cid': cliente.id,
                'medio': medio_id,
                'path': path,
                'mime': mime,
                'idem': idem,
            },
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        flash('La solicitud de pago no fue recibida. Revisa tu conexión e intenta de nuevo.', 'danger')
        app.logger.exception('pago insert: %s', exc)
        return redirect(url_for('pagos'))

    flash(f'Comprobante enviado: {folio} · Pendiente a revisión', 'success')
    return redirect(url_for('pagos'))


@app.route('/api/me')
@login_requerido
def api_me():
    c = g.cliente
    return jsonify({
        'id': c.id,
        'nombre': c.nombre,
        'plan': c.plan,
        'activo': c.activo,
    })


# Vercel entry
app.debug = not EN_PRODUCCION

if __name__ == '__main__':
    print('TONYLEX Cliente en http://127.0.0.1:5050')
    app.run(debug=True, host='127.0.0.1', port=5050)
