"""Constantes compartidas del portal de incidencias y pagos."""

REPORTE_CATEGORIAS = {
    'sin_servicio': 'Sin servicio de Internet',
    'internet_lento': 'Internet lento',
    'fibra_danada': 'Fibra óptica dañada',
    'conector_danado': 'Conector o instalación dañada',
    'modem': 'Problemas con el módem',
    'intermitencia': 'Intermitencia del servicio',
    'otro': 'Otro problema',
}

REPORTE_ESTADOS = {
    'recibido': 'Recibido',
    'en_proceso': 'En proceso',
    'completado': 'Completado',
}

PAGO_ESTADOS = {
    'pendiente_revision': 'Pendiente a revisión',
    'registrado': 'Registrado',
    'rechazado': 'Rechazado',
}

BUCKET_COMPROBANTES = 'comprobantes-pago'
BUCKET_REPORTE_FOTOS = 'reporte-fotos'
MAX_COMPROBANTE_BYTES = 10 * 1024 * 1024
MAX_FOTO_REPORTE_BYTES = 8 * 1024 * 1024
COMPROBANTE_MIMES = {
    'image/jpeg', 'image/jpg', 'image/png', 'application/pdf',
}
FOTO_REPORTE_MIMES = {
    'image/jpeg', 'image/jpg', 'image/png', 'image/webp',
}
