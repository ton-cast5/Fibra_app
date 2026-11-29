# TONYLEX Cliente

Portal del abonado (deploy Vercel aparte). Misma base Supabase que TONYLEX padre.

## Variables

Ver `.env.example`. En el servidor (nunca en el browser): `SUPABASE_SERVICE_ROLE_KEY` solo para vincular `cliente_auth` tras OTP.

## Auth

1. Nombre del titular (match normalizado contra `cliente.nombre`)
2. Cliente activo + `portal_habilitado` + `contacto` E.164
3. OTP SMS vía Supabase Auth Phone
4. Sesión Flask + JWT de Auth

Configura Phone Auth + proveedor SMS en el dashboard de Supabase antes de producción.

## Local

```bash
cd portal_cliente
pip install -r requirements.txt
# copia .env
python app.py
```

## Vercel

Root Directory: `portal_cliente`. Mismas variables de entorno.
