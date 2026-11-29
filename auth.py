"""Autenticación: usuarios, login/logout, protección de rutas y cabeceras de seguridad."""
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Blueprint, abort, flash, g, jsonify, redirect, render_template, request, session, url_for,
)
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

MAX_INTENTOS = 5
MINUTOS_BLOQUEO = 15
LONGITUD_MINIMA_PASSWORD = 10
DURACION_SESION = timedelta(hours=12)

ROLES_VALIDOS = ('admin', 'tecnico')
ROL_DEFAULT = 'admin'

# Rutas exclusivas de administrador (gestión de usuarios y bajas definitivas).
ENDPOINTS_SOLO_ADMIN = {
    'auth.crear_usuario',
    'auth.cambiar_activo',
    'auth.cambiar_rol',
    'eliminar_nat',
    'eliminar_cliente',
    'eliminar_nap_model',
    'pagos',
    'staff_portal.pago_detalle',
    'staff_portal.medios_pago_guardar',
    'staff_portal.medios_pago_toggle',
}

ENDPOINTS_PUBLICOS = {
    'auth.login', 'auth.splash', 'auth.splash_done',
    'api_v1.login',
    'static', 'health_check', 'service_worker', 'manifest',
}
METODOS_SEGUROS = {'GET', 'HEAD', 'OPTIONS'}

# Hash de referencia para que un usuario inexistente tarde lo mismo que uno real.
_HASH_FALSO = generate_password_hash('fibra-manager-usuario-inexistente')


def _validar_password(password, confirmacion):
    if len(password) < LONGITUD_MINIMA_PASSWORD:
        return f'La contraseña debe tener al menos {LONGITUD_MINIMA_PASSWORD} caracteres.'
    if password != confirmacion:
        return 'Las contraseñas no coinciden.'
    return None


def _destino_seguro(destino):
    if destino and destino.startswith('/') and not destino.startswith('//') and '\\' not in destino:
        return destino
    return None


def _quiere_json():
    return (
        request.path.startswith('/api/')
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.accept_mimetypes.best == 'application/json'
    )


def init_auth(app, db, ahora, en_produccion):
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=en_produccion,
        PERMANENT_SESSION_LIFETIME=DURACION_SESION,
    )

    class Usuario(db.Model):
        __tablename__ = 'usuario'

        id = db.Column(db.Integer, primary_key=True)
        username = db.Column(db.String(50), unique=True, nullable=False)
        nombre = db.Column(db.String(120), nullable=False)
        password_hash = db.Column(db.String(255), nullable=False)
        rol = db.Column(db.String(20), nullable=False, default=ROL_DEFAULT)
        activo = db.Column(db.Boolean, nullable=False, default=True)
        intentos_fallidos = db.Column(db.Integer, nullable=False, default=0)
        bloqueado_hasta = db.Column(db.DateTime, nullable=True)
        ultimo_acceso = db.Column(db.DateTime, nullable=True)
        sesion_version = db.Column(db.Integer, nullable=False, default=1)
        creado_en = db.Column(db.DateTime, nullable=False, default=ahora)

        @property
        def es_admin(self):
            return (self.rol or ROL_DEFAULT) == 'admin'

        @property
        def es_tecnico(self):
            return (self.rol or ROL_DEFAULT) == 'tecnico'

        @property
        def rol_etiqueta(self):
            return 'Administrador' if self.es_admin else 'Técnico'

        def set_password(self, password):
            self.password_hash = generate_password_hash(password)
            # Cierra las sesiones abiertas con la contraseña anterior.
            self.sesion_version = (self.sesion_version or 0) + 1

        def check_password(self, password):
            return check_password_hash(self.password_hash, password)

    def _asegurar_columna_rol():
        """Agrega usuario.rol si la tabla ya existía sin ese campo."""
        try:
            with app.app_context():
                inspector = inspect(db.engine)
                if 'usuario' not in inspector.get_table_names():
                    return
                cols = {c['name'] for c in inspector.get_columns('usuario')}
                if 'rol' in cols:
                    return
                with db.engine.begin() as conn:
                    conn.execute(text(
                        "ALTER TABLE usuario ADD COLUMN IF NOT EXISTS "
                        "rol VARCHAR(20) NOT NULL DEFAULT 'admin'"
                    ))
        except Exception as exc:
            app.logger.warning('No se pudo asegurar columna usuario.rol: %s', exc)

    _asegurar_columna_rol()

    bp = Blueprint('auth', __name__)

    def _iniciar_sesion(usuario):
        session.clear()
        session.permanent = True
        session['uid'] = usuario.id
        session['sv'] = usuario.sesion_version
        session['splash_ok'] = True

    @bp.route('/splash')
    def splash():
        destino = _destino_seguro(request.args.get('next')) or url_for('auth.login')
        if session.get('splash_ok'):
            return redirect(destino)
        return render_template('splash.html', next_url=url_for('auth.splash_done', next=destino))

    @bp.route('/splash/done')
    def splash_done():
        session['splash_ok'] = True
        destino = _destino_seguro(request.args.get('next')) or url_for('auth.login')
        return redirect(destino)

    @bp.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'GET':
            if session.get('uid'):
                return redirect(url_for('dashboard'))
            if not session.get('splash_ok'):
                return redirect(url_for('auth.splash', next=url_for('auth.login')))
            return render_template('login.html', next=_destino_seguro(request.args.get('next')))

        username = (request.form.get('username') or '').strip().lower()
        password = request.form.get('password') or ''
        destino = _destino_seguro(request.form.get('next'))
        usuario = Usuario.query.filter_by(username=username).first() if username else None
        momento = ahora()

        if usuario and usuario.bloqueado_hasta and usuario.bloqueado_hasta > momento:
            minutos = max(1, int((usuario.bloqueado_hasta - momento).total_seconds() // 60) + 1)
            flash(f'Demasiados intentos fallidos. Intenta de nuevo en {minutos} min.', 'danger')
            return render_template('login.html', next=destino, username=username), 429

        valido = usuario.check_password(password) if usuario else check_password_hash(_HASH_FALSO, password)
        if usuario and valido and usuario.activo:
            usuario.intentos_fallidos = 0
            usuario.bloqueado_hasta = None
            usuario.ultimo_acceso = momento
            db.session.commit()
            _iniciar_sesion(usuario)
            return redirect(destino or url_for('dashboard'))

        if usuario:
            usuario.intentos_fallidos = (usuario.intentos_fallidos or 0) + 1
            if usuario.intentos_fallidos >= MAX_INTENTOS:
                usuario.intentos_fallidos = 0
                usuario.bloqueado_hasta = momento + timedelta(minutes=MINUTOS_BLOQUEO)
            db.session.commit()
        flash('Usuario o contraseña incorrectos.', 'danger')
        return render_template('login.html', next=destino, username=username), 401

    @bp.route('/logout', methods=['POST'])
    def logout():
        session.clear()
        flash('Sesión cerrada.', 'success')
        return redirect(url_for('auth.login'))

    @bp.route('/usuarios')
    def usuarios():
        lista = Usuario.query.order_by(Usuario.activo.desc(), Usuario.nombre).all()
        return render_template(
            'usuarios.html',
            usuarios=lista,
            longitud_minima=LONGITUD_MINIMA_PASSWORD,
            ahora=ahora(),
            roles_validos=ROLES_VALIDOS,
        )

    @bp.route('/usuarios/nuevo', methods=['POST'])
    def crear_usuario():
        if not getattr(g, 'usuario', None) or not g.usuario.es_admin:
            flash('Solo un administrador puede crear usuarios.', 'danger')
            return redirect(url_for('auth.usuarios'))

        username = (request.form.get('username') or '').strip().lower()
        nombre = (request.form.get('nombre') or '').strip()
        password = request.form.get('password') or ''
        rol = (request.form.get('rol') or ROL_DEFAULT).strip().lower()
        error = _validar_password(password, request.form.get('password_confirmacion') or '')
        if rol not in ROLES_VALIDOS:
            error = 'El rol debe ser Administrador o Técnico.'
        elif not username or not nombre:
            error = 'Usuario y nombre son obligatorios.'
        elif len(username) > 50 or not username.replace('.', '').replace('_', '').replace('-', '').isalnum():
            error = 'El usuario solo puede tener letras, números, punto, guion y guion bajo.'
        elif Usuario.query.filter_by(username=username).first():
            error = f'El usuario "{username}" ya existe.'
        if error:
            flash(error, 'danger')
            return redirect(url_for('auth.usuarios'))

        nuevo = Usuario(username=username, nombre=nombre[:120], rol=rol)
        nuevo.set_password(password)
        db.session.add(nuevo)
        db.session.commit()
        etiqueta = 'Administrador' if rol == 'admin' else 'Técnico'
        flash(f'Usuario "{username}" creado como {etiqueta}.', 'success')
        return redirect(url_for('auth.usuarios'))

    @bp.route('/usuarios/<int:usuario_id>/rol', methods=['POST'])
    def cambiar_rol(usuario_id):
        if not getattr(g, 'usuario', None) or not g.usuario.es_admin:
            flash('Solo un administrador puede cambiar roles.', 'danger')
            return redirect(url_for('auth.usuarios'))
        usuario = db.get_or_404(Usuario, usuario_id)
        if usuario.id == g.usuario.id:
            flash('No puedes cambiar tu propio rol.', 'danger')
            return redirect(url_for('auth.usuarios'))
        rol = (request.form.get('rol') or '').strip().lower()
        if rol not in ROLES_VALIDOS:
            flash('Rol no válido.', 'danger')
            return redirect(url_for('auth.usuarios'))
        usuario.rol = rol
        db.session.commit()
        flash(f'Rol de "{usuario.username}" actualizado a {usuario.rol_etiqueta}.', 'success')
        return redirect(url_for('auth.usuarios'))

    @bp.route('/usuarios/<int:usuario_id>/activo', methods=['POST'])
    def cambiar_activo(usuario_id):
        if not getattr(g, 'usuario', None) or not g.usuario.es_admin:
            flash('Solo un administrador puede activar o desactivar usuarios.', 'danger')
            return redirect(url_for('auth.usuarios'))
        usuario = db.get_or_404(Usuario, usuario_id)
        if usuario.id == g.usuario.id:
            flash('No puedes desactivar tu propio usuario.', 'danger')
            return redirect(url_for('auth.usuarios'))
        usuario.activo = not usuario.activo
        usuario.sesion_version += 1
        db.session.commit()
        estado = 'activado' if usuario.activo else 'desactivado'
        flash(f'Usuario "{usuario.username}" {estado}.', 'success')
        return redirect(url_for('auth.usuarios'))

    @bp.route('/usuarios/<int:usuario_id>/password', methods=['POST'])
    def cambiar_password(usuario_id):
        usuario = db.get_or_404(Usuario, usuario_id)
        es_propio = usuario.id == g.usuario.id
        if not es_propio and not g.usuario.es_admin:
            flash('Solo un administrador puede restablecer contraseñas de otros usuarios.', 'danger')
            return redirect(url_for('auth.usuarios'))
        if es_propio and not usuario.check_password(request.form.get('password_actual') or ''):
            flash('La contraseña actual no es correcta.', 'danger')
            return redirect(url_for('auth.usuarios'))
        password = request.form.get('password') or ''
        error = _validar_password(password, request.form.get('password_confirmacion') or '')
        if error:
            flash(error, 'danger')
            return redirect(url_for('auth.usuarios'))

        usuario.set_password(password)
        usuario.intentos_fallidos = 0
        usuario.bloqueado_hasta = None
        db.session.commit()
        if es_propio:
            _iniciar_sesion(usuario)
        flash(f'Contraseña de "{usuario.username}" actualizada.', 'success')
        return redirect(url_for('auth.usuarios'))

    app.register_blueprint(bp)

    def requiere_admin(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            usuario = getattr(g, 'usuario', None)
            if not usuario or not usuario.es_admin:
                if _quiere_json():
                    return jsonify({'error': 'Se requiere rol de administrador.'}), 403
                flash('Esta acción requiere rol de administrador.', 'danger')
                return redirect(url_for('dashboard'))
            return view(*args, **kwargs)
        return wrapper

    app.requiere_admin = requiere_admin

    @app.before_request
    def proteger_rutas():
        if request.method not in METODOS_SEGUROS:
            origen = request.headers.get('Origin') or request.headers.get('Referer')
            if origen and urlparse(origen).netloc != request.host:
                abort(403)

        # API móvil: auth por Bearer (manejada en api_v1); no exige cookie de sesión.
        if request.path.startswith('/api/v1/'):
            if request.endpoint == 'api_v1.login' or request.endpoint in ENDPOINTS_PUBLICOS:
                return None
            auth_hdr = request.headers.get('Authorization', '')
            if auth_hdr.lower().startswith('bearer '):
                try:
                    from api_v1 import verificar_token
                    api_user = verificar_token(auth_hdr[7:].strip(), Usuario)
                except Exception:
                    api_user = None
                if api_user:
                    g.usuario = api_user
                    return None
            if session.get('uid'):
                usuario = db.session.get(Usuario, session.get('uid'))
                if usuario and usuario.activo and usuario.sesion_version == session.get('sv'):
                    g.usuario = usuario
                    return None
            return jsonify({'error': 'No autorizado'}), 401

        if request.endpoint in ENDPOINTS_PUBLICOS or request.endpoint is None:
            return None

        uid = session.get('uid')
        usuario = db.session.get(Usuario, uid) if uid else None
        if not usuario or not usuario.activo or usuario.sesion_version != session.get('sv'):
            session.clear()
            if _quiere_json():
                return jsonify({'error': 'Sesión expirada. Vuelve a iniciar sesión.'}), 401
            destino = request.full_path.rstrip('?') if request.method == 'GET' else None
            return redirect(url_for('auth.login', next=destino))
        g.usuario = usuario
        if (
            request.method == 'GET'
            and not session.get('splash_ok')
            and not _quiere_json()
            and request.endpoint not in ('auth.splash', 'auth.splash_done')
        ):
            destino = request.full_path.rstrip('?') or url_for('dashboard')
            return redirect(url_for('auth.splash', next=destino))

        if request.endpoint in ENDPOINTS_SOLO_ADMIN and not usuario.es_admin:
            if _quiere_json():
                return jsonify({'error': 'Se requiere rol de administrador.'}), 403
            flash('Esta acción requiere rol de administrador.', 'danger')
            return redirect(url_for('dashboard'))
        return None

    @app.after_request
    def cabeceras_seguridad(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        # Los servidores de mapas exigen Referer; a sitios externos solo se envía el dominio.
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        if en_produccion:
            response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        if request.endpoint == 'static':
            # CSS/JS/imágenes: cache corto para que el shell no “parpadee” lento en cada carga.
            response.headers['Cache-Control'] = 'public, max-age=86400'
        else:
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.context_processor
    def usuario_actual():
        usuario = getattr(g, 'usuario', None)
        return {
            'usuario_actual': usuario,
            'es_admin': bool(usuario and usuario.es_admin),
            'es_tecnico': bool(usuario and usuario.es_tecnico),
        }

    return Usuario
