"""Módulos staff: incidencias (reportes de fallas) y pagos/comprobantes."""
from __future__ import annotations

import uuid
from datetime import datetime

from flask import (
    Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for,
)
from sqlalchemy import String, cast, or_, text
from sqlalchemy.orm import joinedload

from portal_constants import (
    BUCKET_COMPROBANTES,
    BUCKET_REPORTE_FOTOS,
    PAGO_ESTADOS,
    REPORTE_CATEGORIAS,
    REPORTE_ESTADOS,
)


def init_staff_portal(
    app,
    db,
    Cliente,
    Nat,
    NapModel,
    preparar_ocupacion_nats,
    storage_sign_url,
):
    """Registra modelos y rutas de Reportes/Pagos del padre."""

    class MedioPago(db.Model):
        __tablename__ = 'medio_pago'
        id = db.Column(db.Integer, primary_key=True)
        nombre = db.Column(db.String(120), nullable=False)
        activo = db.Column(db.Boolean, nullable=False, default=True)
        orden = db.Column(db.Integer, nullable=False, default=100)
        creado_en = db.Column(db.DateTime(timezone=True))

    class ClienteAuth(db.Model):
        __tablename__ = 'cliente_auth'
        id = db.Column(db.Integer, primary_key=True)
        cliente_id = db.Column(db.Integer, db.ForeignKey('cliente.id'), nullable=False, unique=True)
        auth_user_id = db.Column(db.String(36), nullable=False, unique=True)
        creado_en = db.Column(db.DateTime(timezone=True))
        actualizado_en = db.Column(db.DateTime(timezone=True))

    class ReporteSolicitud(db.Model):
        __tablename__ = 'reporte_solicitud'
        id = db.Column(db.String(36), primary_key=True)
        folio = db.Column(db.String(32), nullable=False, unique=True)
        cliente_id = db.Column(db.Integer, db.ForeignKey('cliente.id'), nullable=False, index=True)
        categoria = db.Column(db.String(64), nullable=False)
        descripcion = db.Column(db.Text, nullable=False)
        foto_path = db.Column(db.Text)
        estado = db.Column(db.String(32), nullable=False, default='recibido')
        creado_en = db.Column(db.DateTime(timezone=True))
        actualizado_en = db.Column(db.DateTime(timezone=True))
        idempotency_key = db.Column(db.String(64), nullable=False)

        cliente = db.relationship('Cliente', backref=db.backref('reportes_falla', lazy='dynamic'))
        observaciones = db.relationship(
            'ReporteObservacion',
            backref='reporte',
            lazy='dynamic',
            order_by='ReporteObservacion.creado_en',
        )

        @property
        def categoria_etiqueta(self):
            return REPORTE_CATEGORIAS.get(self.categoria, self.categoria)

        @property
        def estado_etiqueta(self):
            return REPORTE_ESTADOS.get(self.estado, self.estado)

    class ReporteObservacion(db.Model):
        __tablename__ = 'reporte_observacion'
        id = db.Column(db.Integer, primary_key=True)
        reporte_id = db.Column(db.String(36), db.ForeignKey('reporte_solicitud.id'), nullable=False)
        usuario_id = db.Column(db.Integer, db.ForeignKey('usuario.id'))
        texto = db.Column(db.Text, nullable=False)
        creado_en = db.Column(db.DateTime(timezone=True))

        autor = db.relationship('Usuario')

    class PagoSolicitud(db.Model):
        __tablename__ = 'pago_solicitud'
        id = db.Column(db.String(36), primary_key=True)
        folio = db.Column(db.String(32), nullable=False, unique=True)
        cliente_id = db.Column(db.Integer, db.ForeignKey('cliente.id'), nullable=False, index=True)
        medio_pago_id = db.Column(db.Integer, db.ForeignKey('medio_pago.id'), nullable=False)
        fecha_pago = db.Column(db.Date, nullable=False)
        comprobante_path = db.Column(db.Text, nullable=False)
        mime = db.Column(db.String(120))
        estado = db.Column(db.String(32), nullable=False, default='pendiente_revision')
        motivo_rechazo = db.Column(db.Text)
        revisado_por = db.Column(db.Integer, db.ForeignKey('usuario.id'))
        revisado_en = db.Column(db.DateTime(timezone=True))
        creado_en = db.Column(db.DateTime(timezone=True))
        actualizado_en = db.Column(db.DateTime(timezone=True))
        idempotency_key = db.Column(db.String(64), nullable=False)

        cliente = db.relationship('Cliente', backref=db.backref('pagos_solicitud', lazy='dynamic'))
        medio = db.relationship('MedioPago')
        revisor = db.relationship('Usuario', foreign_keys=[revisado_por])

        @property
        def estado_etiqueta(self):
            return PAGO_ESTADOS.get(self.estado, self.estado)

    class PaymentHistory(db.Model):
        __tablename__ = 'payment_history'
        id = db.Column(db.Integer, primary_key=True)
        pago_solicitud_id = db.Column(
            db.String(36), db.ForeignKey('pago_solicitud.id'), nullable=False, unique=True
        )
        cliente_id = db.Column(db.Integer, db.ForeignKey('cliente.id'), nullable=False)
        medio_pago_id = db.Column(db.Integer, db.ForeignKey('medio_pago.id'), nullable=False)
        fecha_pago = db.Column(db.Date, nullable=False)
        aprobado_por = db.Column(db.Integer, db.ForeignKey('usuario.id'))
        aprobado_en = db.Column(db.DateTime(timezone=True))
        comprobante_path = db.Column(db.Text, nullable=False)
        creado_en = db.Column(db.DateTime(timezone=True))

    bp = Blueprint('staff_portal', __name__)

    def _es_admin():
        u = getattr(g, 'usuario', None) or getattr(g, 'usuario_actual', None)
        return bool(u and getattr(u, 'es_admin', False))

    def _require_admin():
        if not _es_admin():
            abort(403)

    def _metricas_red():
        clientes_activos = Cliente.query.filter_by(activo=True).count()
        todas_nats = Nat.query.options(joinedload(Nat.modelo)).all()
        preparar_ocupacion_nats(todas_nats)
        total_nats = len(todas_nats)
        nats_activas = sum(1 for nat in todas_nats if nat.puertos_usados > 0)
        nats_con_capacidad = [n for n in todas_nats if n.puertos_total and n.puertos_total > 0]
        ocupacion_promedio = 0
        if nats_con_capacidad:
            ocupacion_promedio = sum(n.porcentaje_uso for n in nats_con_capacidad) / len(nats_con_capacidad)
        nats_criticas = [nat for nat in todas_nats if nat.porcentaje_uso >= 80]
        troncales_labels = ['Distribución', 'Empalmes']
        troncales_ocupacion = []
        troncales_colors = ['#10b981', '#6366f1']
        for tipo in ['distribucion', 'empalme']:
            nats_tipo = [n for n in todas_nats if n.tipo_caja == tipo]
            con_cap = [n for n in nats_tipo if n.puertos_total > 0]
            if con_cap:
                troncales_ocupacion.append(round(sum(n.porcentaje_uso for n in con_cap) / len(con_cap)))
            else:
                troncales_ocupacion.append(len(nats_tipo))
        metricas = {
            'clientes_activos': clientes_activos,
            'ocupacion_promedio': round(ocupacion_promedio, 1),
            'nats_activas': nats_activas,
            'total_nats': total_nats,
            'nats_criticas': len(nats_criticas),
            'troncales_labels': troncales_labels,
            'troncales_ocupacion': troncales_ocupacion,
            'troncales_colors': troncales_colors,
        }
        return metricas, nats_criticas

    def reportes_avanzados():
        tab = (request.args.get('tab') or 'incidencias').strip().lower()
        if tab not in ('incidencias', 'red'):
            tab = 'incidencias'

        metricas = None
        nats_criticas = []
        if tab == 'red':
            metricas, nats_criticas = _metricas_red()

        q = ReporteSolicitud.query.options(joinedload(ReporteSolicitud.cliente))
        categoria = (request.args.get('categoria') or '').strip()
        estado = (request.args.get('estado') or '').strip()
        cliente_q = (request.args.get('q') or '').strip()
        fecha_desde = (request.args.get('desde') or '').strip()
        fecha_hasta = (request.args.get('hasta') or '').strip()

        if categoria and categoria in REPORTE_CATEGORIAS:
            q = q.filter(ReporteSolicitud.categoria == categoria)
        if estado and estado in REPORTE_ESTADOS:
            q = q.filter(ReporteSolicitud.estado == estado)
        if cliente_q:
            like = f'%{cliente_q}%'
            q = q.join(Cliente).filter(
                or_(Cliente.nombre.ilike(like), cast(Cliente.id, String).ilike(like))
            )
        if fecha_desde:
            q = q.filter(ReporteSolicitud.creado_en >= fecha_desde)
        if fecha_hasta:
            q = q.filter(ReporteSolicitud.creado_en < f'{fecha_hasta} 23:59:59')

        reportes = q.order_by(ReporteSolicitud.creado_en.desc()).limit(200).all()
        pendientes = ReporteSolicitud.query.filter(
            ReporteSolicitud.estado.in_(('recibido', 'en_proceso'))
        ).count()

        return render_template(
            'reportes_avanzados.html',
            tab=tab,
            reportes=reportes,
            pendientes=pendientes,
            categorias=REPORTE_CATEGORIAS,
            estados=REPORTE_ESTADOS,
            filtros={
                'categoria': categoria,
                'estado': estado,
                'q': cliente_q,
                'desde': fecha_desde,
                'hasta': fecha_hasta,
            },
            metricas=metricas,
            nats_criticas=nats_criticas,
        )

    def pagos():
        _require_admin()
        estado = (request.args.get('estado') or '').strip()
        qtext = (request.args.get('q') or '').strip()
        q = PagoSolicitud.query.options(
            joinedload(PagoSolicitud.cliente),
            joinedload(PagoSolicitud.medio),
            joinedload(PagoSolicitud.revisor),
        )
        if estado and estado in PAGO_ESTADOS:
            q = q.filter(PagoSolicitud.estado == estado)
        if qtext:
            like = f'%{qtext}%'
            q = q.join(Cliente).filter(
                or_(Cliente.nombre.ilike(like), cast(Cliente.id, String).ilike(like))
            )
        solicitudes = q.order_by(PagoSolicitud.creado_en.desc()).limit(200).all()
        pendientes = PagoSolicitud.query.filter_by(estado='pendiente_revision').count()
        medios = MedioPago.query.order_by(MedioPago.orden.asc(), MedioPago.id.asc()).all()
        return render_template(
            'pagos.html',
            solicitudes=solicitudes,
            pendientes=pendientes,
            estados=PAGO_ESTADOS,
            filtros={'estado': estado, 'q': qtext},
            medios=medios,
        )

    @bp.route('/reportes/<reporte_id>', methods=['GET', 'POST'])
    def reporte_detalle(reporte_id):
        try:
            uuid.UUID(str(reporte_id))
        except ValueError:
            abort(404)
        reporte = ReporteSolicitud.query.options(
            joinedload(ReporteSolicitud.cliente)
        ).filter_by(id=str(reporte_id)).first_or_404()

        if request.method == 'POST':
            accion = (request.form.get('accion') or '').strip()
            if accion == 'observacion':
                texto = (request.form.get('texto') or '').strip()
                if not texto:
                    flash('Escribe una observación.', 'danger')
                else:
                    autor = getattr(g, 'usuario', None)
                    obs = ReporteObservacion(
                        reporte_id=reporte.id,
                        usuario_id=autor.id if autor else None,
                        texto=texto,
                    )
                    reporte.actualizado_en = datetime.utcnow()
                    if reporte.estado == 'recibido':
                        reporte.estado = 'en_proceso'
                    db.session.add(obs)
                    db.session.commit()
                    flash('Observación agregada.', 'success')
                return redirect(url_for('staff_portal.reporte_detalle', reporte_id=reporte.id))

            if accion == 'estado':
                nuevo = (request.form.get('estado') or '').strip()
                if nuevo not in REPORTE_ESTADOS:
                    flash('Estado inválido.', 'danger')
                else:
                    reporte.estado = nuevo
                    reporte.actualizado_en = datetime.utcnow()
                    db.session.commit()
                    flash(f'Estado actualizado a {REPORTE_ESTADOS[nuevo]}.', 'success')
                return redirect(url_for('staff_portal.reporte_detalle', reporte_id=reporte.id))

        observaciones = (
            ReporteObservacion.query
            .options(joinedload(ReporteObservacion.autor))
            .filter_by(reporte_id=reporte.id)
            .order_by(ReporteObservacion.creado_en.asc())
            .all()
        )
        foto_url = None
        if reporte.foto_path:
            foto_url = storage_sign_url(BUCKET_REPORTE_FOTOS, reporte.foto_path, expires_in=120)

        return render_template(
            'reporte_detalle.html',
            reporte=reporte,
            observaciones=observaciones,
            estados=REPORTE_ESTADOS,
            foto_url=foto_url,
        )

    @bp.route('/pagos/<pago_id>', methods=['GET', 'POST'])
    def pago_detalle(pago_id):
        _require_admin()
        try:
            uuid.UUID(str(pago_id))
        except ValueError:
            abort(404)
        pago = PagoSolicitud.query.options(
            joinedload(PagoSolicitud.cliente),
            joinedload(PagoSolicitud.medio),
            joinedload(PagoSolicitud.revisor),
        ).filter_by(id=str(pago_id)).first_or_404()

        if request.method == 'POST':
            accion = (request.form.get('accion') or '').strip()
            admin_id = getattr(g, 'usuario').id
            try:
                if accion == 'aprobar':
                    db.session.execute(
                        text('SELECT public.aprobar_pago_solicitud(:id, :admin)'),
                        {'id': str(pago.id), 'admin': admin_id},
                    )
                    db.session.commit()
                    flash('Comprobante registrado.', 'success')
                elif accion == 'rechazar':
                    motivo = (request.form.get('motivo') or '').strip()
                    if not motivo:
                        flash('El motivo de rechazo es obligatorio.', 'danger')
                        return redirect(url_for('staff_portal.pago_detalle', pago_id=pago.id))
                    db.session.execute(
                        text('SELECT public.rechazar_pago_solicitud(:id, :admin, :motivo)'),
                        {'id': str(pago.id), 'admin': admin_id, 'motivo': motivo},
                    )
                    db.session.commit()
                    flash('Solicitud rechazada.', 'success')
                else:
                    flash('Acción no válida.', 'danger')
            except Exception as exc:
                db.session.rollback()
                flash(f'No se pudo procesar: {exc}', 'danger')
            return redirect(url_for('staff_portal.pago_detalle', pago_id=pago.id))

        comprobante_url = storage_sign_url(
            BUCKET_COMPROBANTES, pago.comprobante_path, expires_in=120
        )
        return render_template(
            'pago_detalle.html',
            pago=pago,
            comprobante_url=comprobante_url,
            estados=PAGO_ESTADOS,
        )

    @bp.route('/pagos/medios', methods=['POST'])
    def medios_pago_guardar():
        _require_admin()
        nombre = (request.form.get('nombre') or '').strip()
        if not nombre:
            flash('Nombre del medio requerido.', 'danger')
            return redirect(url_for('pagos'))
        orden = request.form.get('orden', type=int) or 100
        db.session.add(MedioPago(nombre=nombre, activo=True, orden=orden))
        db.session.commit()
        flash('Medio de pago agregado.', 'success')
        return redirect(url_for('pagos'))

    @bp.route('/pagos/medios/<int:medio_id>/toggle', methods=['POST'])
    def medios_pago_toggle(medio_id):
        _require_admin()
        medio = MedioPago.query.get_or_404(medio_id)
        medio.activo = not medio.activo
        db.session.commit()
        flash('Medio actualizado.', 'success')
        return redirect(url_for('pagos'))

    @bp.route('/api/staff/inbox-counts')
    def inbox_counts():
        data = {
            'reportes_abiertos': ReporteSolicitud.query.filter(
                ReporteSolicitud.estado.in_(('recibido', 'en_proceso'))
            ).count(),
            'pagos_pendientes': 0,
        }
        if _es_admin():
            data['pagos_pendientes'] = PagoSolicitud.query.filter_by(
                estado='pendiente_revision'
            ).count()
        return jsonify(data)

    app.register_blueprint(bp)
    app.add_url_rule('/reportes', endpoint='reportes_avanzados', view_func=reportes_avanzados)
    app.add_url_rule('/pagos', endpoint='pagos', view_func=pagos)

    return {
        'MedioPago': MedioPago,
        'ClienteAuth': ClienteAuth,
        'ReporteSolicitud': ReporteSolicitud,
        'ReporteObservacion': ReporteObservacion,
        'PagoSolicitud': PagoSolicitud,
        'PaymentHistory': PaymentHistory,
    }
