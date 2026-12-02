-- ==============================================================================
-- KIPUSTOCK - ACTIVACIÓN DE RLS Y CIERRE DE ACCESO DIRECTO POSTGREST (public)
-- Arquitectura: 100% acceso vía Backend FastAPI (SQLAlchemy / rol postgres)
-- Sin consultas directas desde frontend con anon key ni Supabase Auth.
-- ==============================================================================

BEGIN;

-- 1. Activar Row Level Security (sin FORCE para no afectar al owner/postgres ni service_role)
ALTER TABLE public.productos_propios      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.items_lote             ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ventas                 ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.alertas_productos      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.configuracion_tienda   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pedidos_web            ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tiendas_personalizadas ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.clientes               ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tarifas_envio          ENABLE ROW LEVEL SECURITY;

-- 2. Revocar privilegios por defecto en tablas y secuencias a los roles de la Data API
--    (Defensa en profundidad: también bloquea TRUNCATE y referencias, que RLS no controla)
REVOKE ALL ON TABLE
    public.productos_propios,
    public.items_lote,
    public.ventas,
    public.alertas_productos,
    public.configuracion_tienda,
    public.pedidos_web,
    public.tiendas_personalizadas,
    public.clientes,
    public.tarifas_envio
FROM anon, authenticated;

REVOKE ALL ON SEQUENCE
    public.productos_propios_id_seq,
    public.items_lote_id_seq,
    public.ventas_id_seq,
    public.alertas_productos_id_seq,
    public.configuracion_tienda_id_seq,
    public.pedidos_web_id_seq,
    public.tiendas_personalizadas_id_seq,
    public.clientes_id_seq,
    public.tarifas_envio_id_seq
FROM anon, authenticated;

-- 3. Políticas explícitas de denegación para anon y authenticated
--    - Resuelve el error "RLS Disabled in Public"
--    - Resuelve el aviso informativo "RLS Enabled No Policy"
--    - No dispara la alerta "RLS Policy Always True" (usa false, no true)
--    - El backend (postgres / service_role) mantiene acceso total vía BYPASSRLS

-- productos_propios
DROP POLICY IF EXISTS "deny_client_api_productos_propios" ON public.productos_propios;
CREATE POLICY "deny_client_api_productos_propios"
    ON public.productos_propios
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- items_lote
DROP POLICY IF EXISTS "deny_client_api_items_lote" ON public.items_lote;
CREATE POLICY "deny_client_api_items_lote"
    ON public.items_lote
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- ventas
DROP POLICY IF EXISTS "deny_client_api_ventas" ON public.ventas;
CREATE POLICY "deny_client_api_ventas"
    ON public.ventas
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- alertas_productos
DROP POLICY IF EXISTS "deny_client_api_alertas_productos" ON public.alertas_productos;
CREATE POLICY "deny_client_api_alertas_productos"
    ON public.alertas_productos
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- configuracion_tienda
DROP POLICY IF EXISTS "deny_client_api_configuracion_tienda" ON public.configuracion_tienda;
CREATE POLICY "deny_client_api_configuracion_tienda"
    ON public.configuracion_tienda
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- pedidos_web
DROP POLICY IF EXISTS "deny_client_api_pedidos_web" ON public.pedidos_web;
CREATE POLICY "deny_client_api_pedidos_web"
    ON public.pedidos_web
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- tiendas_personalizadas
DROP POLICY IF EXISTS "deny_client_api_tiendas_personalizadas" ON public.tiendas_personalizadas;
CREATE POLICY "deny_client_api_tiendas_personalizadas"
    ON public.tiendas_personalizadas
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- clientes
DROP POLICY IF EXISTS "deny_client_api_clientes" ON public.clientes;
CREATE POLICY "deny_client_api_clientes"
    ON public.clientes
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

-- tarifas_envio
DROP POLICY IF EXISTS "deny_client_api_tarifas_envio" ON public.tarifas_envio;
CREATE POLICY "deny_client_api_tarifas_envio"
    ON public.tarifas_envio
    FOR ALL
    TO anon, authenticated
    USING (false)
    WITH CHECK (false);

COMMIT;
