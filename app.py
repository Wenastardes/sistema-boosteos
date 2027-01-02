from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
import sqlite3
import hashlib
import re
import time
import traceback
from types import SimpleNamespace
from datetime import timedelta, datetime, timezone
from functools import wraps
import os
import json
from eldorado_seller_api import EldoradoSellerAPI

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'tu_clave_secreta_muy_segura_12345')
app.permanent_session_lifetime = timedelta(days=30)
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_NAME = os.path.join(BASE_DIR, 'database.db')


# ============================================================================
# FUNCIONES DE BASE DE DATOS Y ESTADÍSTICAS
# ============================================================================

def crear_conexion():
    """Crea una conexión a la base de datos SQLite"""
    try:
        conexion = sqlite3.connect(DB_NAME, timeout=15)
        conexion.row_factory = sqlite3.Row
        return conexion
    except Exception as e:
        print(f"Error al conectar a SQLite: {e}")
        return None

def hash_password(password):
    """Genera un hash de la contraseña"""
    return hashlib.sha256((password or '').encode()).hexdigest()

def verificar_login(username, password):
    """Verifica las credenciales del usuario"""
    conexion = crear_conexion()
    if not conexion:
        return None

    cursor = conexion.cursor()
    try:
        password_hash = hash_password(password)
        cursor.execute(
            "SELECT id, nombre_usuario, nombre_completo, es_admin FROM usuarios WHERE LOWER(nombre_usuario) = LOWER(?) AND password_hash = ?",
            ((username or '').strip(), password_hash)
        )
        return cursor.fetchone()
    except Exception as e:
        print(f"Error en verificar_login: {e}")
        return None
    finally:
        cursor.close()
        conexion.close()

def usuario_actual_nombre():
    return (session.get('username') or '').strip().lower()

def es_admin_o_krefard():
    return bool(session.get('es_admin')) or usuario_actual_nombre() in ('krefard', 'admin')

def limpiar_perspectiva_sesion():
    session.pop('ver_usuario_id', None)
    session.pop('ver_usuario_nombre', None)

def resolver_usuario_objetivo(cursor, permitir_query=False):
    username = usuario_actual_nombre()
    es_admin_vista = es_admin_o_krefard()
    usuarios_lista = []
    usuario_inspeccionado = None

    try:
        target_user_id = int(session.get('user_id') or 0)
    except (TypeError, ValueError):
        target_user_id = 0
    target_username = username

    if not es_admin_vista:
        limpiar_perspectiva_sesion()
        return target_user_id, target_username, None, usuarios_lista

    cursor.execute("SELECT id, nombre_usuario, nombre_completo, es_admin FROM usuarios ORDER BY id ASC")
    usuarios_lista = cursor.fetchall()

    if permitir_query:
        if (
            'limpiar_usuario' in request.args
            or 'reset' in request.args
            or 'volver_admin' in request.args
        ):
            limpiar_perspectiva_sesion()
            ver_usuario = ''
        elif 'ver_usuario' in request.args:
            ver_usuario = (request.args.get('ver_usuario') or '').strip().lower()
            if not ver_usuario or ver_usuario in ('yo', 'propio'):
                limpiar_perspectiva_sesion()
                ver_usuario = ''
            else:
                encontrado = next(
                    (u for u in usuarios_lista if (u['nombre_usuario'] or '').strip().lower() == ver_usuario),
                    None
                )
                if encontrado:
                    session['ver_usuario_id'] = int(encontrado['id'])
                    session['ver_usuario_nombre'] = (encontrado['nombre_usuario'] or '').strip().lower()
                else:
                    limpiar_perspectiva_sesion()
                    ver_usuario = ''
        else:
            ver_usuario = (session.get('ver_usuario_nombre') or '').strip().lower()
    else:
        ver_usuario = (session.get('ver_usuario_nombre') or '').strip().lower()

    if ver_usuario:
        for u in usuarios_lista:
            if (u['nombre_usuario'] or '').strip().lower() == ver_usuario:
                usuario_inspeccionado = u
                target_user_id = int(u['id'])
                target_username = (u['nombre_usuario'] or '').strip().lower()
                break
        else:
            limpiar_perspectiva_sesion()

    return target_user_id, target_username, usuario_inspeccionado, usuarios_lista

def es_solo_correos_inbox():
    return usuario_actual_nombre() == 'xhariz'

def es_solo_matias():
    return usuario_actual_nombre() == 'matias'

def puede_ver_secciones_gero():
    return usuario_actual_nombre() in ('gero', 'krefard', 'admin', 'milcao')

def puede_ver_secciones_matias():
    return usuario_actual_nombre() in ('matias', 'milcao', 'krefard', 'admin')

def puede_ver_inbox_comprados():
    return usuario_actual_nombre() in ('milcao', 'krefard', 'admin')

def puede_ver_seccion_ic():
    return usuario_actual_nombre() in ('milcao', 'krefard', 'admin')

def puede_agregar_cuentas_venta():
    return usuario_actual_nombre() in ('milcao', 'pache', 'krefard', 'admin')

def puede_ver_consultas_eldorado():
    return es_admin_o_krefard() or usuario_actual_nombre() in ('milcao', 'pache')

def extraer_usuario_de_nota(nota, usuarios_conocidos):
    """Intenta identificar qué usuario subió el registro a partir de la columna notas."""
    if not nota:
        return None
    nota_limpia = nota.strip()
    nota_lower = nota_limpia.lower()

    match = re.search(r'subido por:\s*([a-zA-Z0-9_-]+)', nota_lower)
    if match:
        candidato = match.group(1).strip()
        for u in usuarios_conocidos:
            if candidato == u.lower():
                return u
        return candidato

    for u in usuarios_conocidos:
        u_low = u.lower()
        if (
            nota_lower == u_low
            or nota_lower.startswith(u_low + " ")
            or nota_lower.startswith(u_low + "(")
            or nota_lower.startswith(u_low + ",")
        ):
            return u

    return None

def calcular_conteos_por_usuario(filas, campo_nota, usuarios_conocidos):
    """Devuelve una lista ordenada de (usuario, cantidad) con cuentas subidas por usuario."""
    conteos = {u: 0 for u in usuarios_conocidos}
    otros = {}

    for fila in filas:
        nota = fila[campo_nota] if campo_nota in fila.keys() else ''
        autor = extraer_usuario_de_nota(nota, usuarios_conocidos)
        if autor:
            if autor in conteos:
                conteos[autor] += 1
            else:
                otros[autor] = otros.get(autor, 0) + 1

    resultado = [(u, cnt) for u, cnt in conteos.items()]
    for u, cnt in sorted(otros.items()):
        resultado.append((u, cnt))
    return resultado

def cargar_secciones_custom(cursor, username):
    """Carga las secciones personalizadas creadas desde el panel admin."""
    try:
        cursor.execute("SELECT * FROM secciones_custom ORDER BY orden ASC, id ASC")
        secciones_rows = cursor.fetchall()
    except Exception:
        return []

    resultado = []
    for s in secciones_rows:
        if username not in ('krefard', 'admin'):
            if username == 'milcao' and not s['visible_milcao']:
                continue
            if username == 'gero' and not s['visible_gero']:
                continue
            if username not in ('milcao', 'gero'):
                continue
        cursor.execute(
            "SELECT * FROM secciones_custom_items WHERE seccion_id = ? ORDER BY id ASC",
            (s['id'],)
        )
        items = [dict(row) for row in cursor.fetchall()]
        resultado.append(SimpleNamespace(
            id=s['id'],
            titulo=s['titulo'],
            descripcion=s['descripcion'] or '',
            color=s['color'] or 'primary',
            orden=s['orden'] or 0,
            visible_milcao=bool(s['visible_milcao']),
            visible_gero=bool(s['visible_gero']),
            items=items,
        ))
    return resultado

def _fetch_scalar_float(cursor, query, params=()):
    try:
        cursor.execute(query, params)
        row = cursor.fetchone()
        if not row:
            return 0.0
        return float(row[0] or 0.0)
    except Exception:
        return 0.0

def calcular_resumen_ganancias(cursor, usuario_id, username):
    username = (username or '').strip().lower()

    boosteos_bruto = _fetch_scalar_float(
        cursor,
        "SELECT COALESCE(SUM(precio), 0) FROM boosteos WHERE usuario_id = ?",
        (usuario_id,)
    )
    ventas_bruto_global = _fetch_scalar_float(
        cursor,
        "SELECT COALESCE(SUM(precio), 0) FROM cuentas_venta WHERE estado = 'Vendida'"
    )
    mitad_ventas_global = ventas_bruto_global / 2.0

    transferencias_recibidas = _fetch_scalar_float(
        cursor,
        "SELECT COALESCE(SUM(monto), 0) FROM transferencias_ganancias WHERE LOWER(usuario_destino) = LOWER(?)",
        (username,)
    )
    ventas_milcao_100_global = _fetch_scalar_float(
        cursor,
        "SELECT COALESCE(SUM(precio), 0) FROM cuentas_venta_milcao WHERE estado = 'Vendida'"
    )
    ventas_milcao_100 = ventas_milcao_100_global if username == 'milcao' else 0.0

    ranked_ic_vendidas_total = _fetch_scalar_float(
        cursor,
        "SELECT COALESCE(SUM(precio), 0) FROM cuentas_ranked_ic WHERE estado = 'Vendida'"
    )

    if username in ('milcao', 'pache'):
        cuentas_50_50 = mitad_ventas_global + transferencias_recibidas
    else:
        cuentas_50_50 = transferencias_recibidas

    cuentas_vendidas_bruto = cuentas_50_50 + ventas_milcao_100

    retirado_boosteos = 0.0
    retirado_cuentas = 0.0
    total_retirado = 0.0
    try:
        cursor.execute(
            """
            SELECT
                COALESCE(SUM(descuento_boosteos), 0) as desc_b,
                COALESCE(SUM(descuento_cuentas), 0) as desc_c,
                COALESCE(SUM(monto_total), 0) as total_ret
            FROM retiros_ganancias
            WHERE usuario_id = ?
            """,
            (usuario_id,)
        )
        ret_row = cursor.fetchone()
        if ret_row:
            retirado_boosteos = float(ret_row['desc_b'] or 0.0)
            retirado_cuentas = float(ret_row['desc_c'] or 0.0)
            total_retirado = float(ret_row['total_ret'] or 0.0)
    except Exception:
        pass

    saldo_boosteos = max(0.0, boosteos_bruto - retirado_boosteos)
    saldo_cuentas_vendidas = max(0.0, cuentas_vendidas_bruto - retirado_cuentas)
    total_ganado = max(0.0, saldo_boosteos + saldo_cuentas_vendidas)

    return {
        'boosteos_bruto': boosteos_bruto,
        'cuentas_vendidas_bruto': cuentas_vendidas_bruto,
        'cuentas_50_50': cuentas_50_50,
        'cuentas_solo_milcao': ventas_milcao_100,
        'ranked_ic_vendidas_total': ranked_ic_vendidas_total,
        'ventas_bruto_global': ventas_bruto_global,
        'mitad_ventas_global': mitad_ventas_global,
        'ventas_milcao_100': ventas_milcao_100,
        'transferencias_recibidas': transferencias_recibidas,
        'retirado_boosteos': retirado_boosteos,
        'retirado_cuentas': retirado_cuentas,
        'total_retirado': total_retirado,
        'saldo_boosteos': saldo_boosteos,
        'saldo_cuentas_vendidas': saldo_cuentas_vendidas,
        'total_ganado': total_ganado,
    }

def _parse_precio(valor, defecto=0.0):
    try:
        parsed = float((str(valor) if valor is not None else '').replace(',', '.').strip())
        return parsed if parsed >= 0 else defecto
    except ValueError:
        return defecto

def _contar_tabla(cursor, tabla):
    try:
        cursor.execute(f"SELECT COUNT(*) as total FROM {tabla}")
        row = cursor.fetchone()
        return int(row['total'] or 0) if row else 0
    except Exception:
        return 0

def _limpiar_notas_ranked_ic(notas):
    """Elimina metadatos de origen/movimiento en Cuentas Ranked IC conservando notas reales."""
    desc = (notas or '').strip()
    if not desc:
        return ''
    partes_limpias = []
    for parte in desc.split(' | '):
        p = parte.strip()
        if not p:
            continue
        p_low = p.lower()
        if (
            p_low.startswith('origen:')
            or p_low.startswith('proveedor:')
            or p_low.startswith('comprado por:')
            or p_low.startswith('movido por:')
        ):
            continue
        partes_limpias.append(p)
    return ' | '.join(partes_limpias)

def _extraer_pass_y_notas_venta(titulo, password_actual, descripcion):
    desc = (descripcion or '').strip()
    pwd = (password_actual or '').strip()

    if not pwd and desc:
        match = re.search(r'(?:^|\|\s*)Pass:\s*([^|]+)', desc, re.IGNORECASE)
        if match:
            pwd = match.group(1).strip()

    partes_limpias = []
    for parte in desc.split(' | '):
        p = parte.strip()
        if not p:
            continue
        p_low = p.lower()
        if (
            p_low.startswith('cuenta:')
            or p_low.startswith('pass:')
            or p_low.startswith('origen:')
            or p_low.startswith('proveedor:')
            or p_low.startswith('comprado por:')
            or p_low.startswith('movido por:')
        ):
            continue
        if titulo and p_low == titulo.strip().lower():
            continue
        partes_limpias.append(p)

    notas_limpias = ' | '.join(partes_limpias)
    return pwd, notas_limpias

def _redirigir_usuario_restringido():
    if es_solo_correos_inbox():
        return redirect(url_for('correos_inbox'))
    if es_solo_matias():
        return redirect(url_for('correos_matias'))
    return redirect(url_for('dashboard'))

def _eldorado_now_iso():
    return datetime.now(timezone.utc).isoformat()

def _extract_eldorado_items(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get("results") or data.get("items") or data.get("data") or []
    return []

def build_secret_details_payload(email: str, password: str) -> dict:
    email = (email or "").strip()
    password = (password or "").strip()
    domain = email.split("@", 1)[1].strip() if "@" in email else ""
    return {
        "structuredDetails": {
            "accountDetails": {
                "accountLogin": email,
                "accountPassword": password,
            },
            "emailDetails": {
                "emailProviderUrl": domain,
                "emailLogin": email,
                "emailPassword": password,
            },
        }
    }

# ============================================================================
# CONCILIACIÓN AUTOMÁTICA DE VENTAS ELDORADO (SIN TOCAR GERO)
# ============================================================================

TABLAS_CUENTAS_VENTA = (
    ("cuentas_venta_milcao", "titulo"),  # Ventas 100% milcao
    ("cuentas_venta", "titulo"),         # Cuentas GC (50/50 milcao y pache)
)

TABLAS_CUENTAS_RANKED = (
    ("cuentas_ranked", "usuario_cuenta"),        # Ranked Ready general
    ("cuentas_ranked_ic", "usuario_cuenta"),     # Ranked IC
    ("cuentas_ranked_matias", "usuario_cuenta"), # Ranked Ready Matías
)

def _extraer_correos_de_orden(order: dict) -> list[str]:
    texto = json.dumps(order, ensure_ascii=False)
    encontrados = {
        m.strip().lower()
        for m in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", texto)
    }
    return list(encontrados)

def _marcar_cuenta_vendida_por_correo(cursor, order_id: str, correo: str) -> dict | None:
    correo_norm = (correo or "").strip().lower()
    if not correo_norm:
        return None

    cursor.execute(
        "SELECT id FROM eldorado_sales_matched WHERE eldorado_order_id = ? AND account_email = ?",
        (order_id, correo_norm),
    )
    if cursor.fetchone():
        return None

    for tabla, col in TABLAS_CUENTAS_VENTA + TABLAS_CUENTAS_RANKED:
        cursor.execute(
            f"SELECT id FROM {tabla} WHERE LOWER(TRIM({col})) = ? AND estado != 'Vendida' LIMIT 1",
            (correo_norm,),
        )
        row = cursor.fetchone()
        if row:
            cursor.execute(f"UPDATE {tabla} SET estado = 'Vendida' WHERE id = ?", (row["id"],))
            cursor.execute(
                """
                INSERT INTO eldorado_sales_matched (eldorado_order_id, account_email, tabla_origen, registro_id, matched_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (order_id, correo_norm, tabla, row["id"], _eldorado_now_iso()),
            )
            return {"tabla": tabla, "id": row["id"], "email": correo_norm}

    return None

def _marcar_cuenta_publicada_por_correo(cursor, correo: str) -> list[dict]:
    correo_norm = (correo or "").strip().lower()
    if not correo_norm:
        return []

    actualizadas = []
    tablas = TABLAS_CUENTAS_VENTA + TABLAS_CUENTAS_RANKED + (
        ("cuentas_venta_gero", "titulo"),
        ("cuentas_ranked_gero", "usuario_cuenta"),
    )
    for tabla, col in tablas:
        cursor.execute(
            f"""
            UPDATE {tabla}
            SET estado = 'Publicada'
            WHERE LOWER(TRIM({col})) = ?
              AND estado NOT IN ('Vendida', 'Publicada')
            """,
            (correo_norm,),
        )
        if cursor.rowcount and cursor.rowcount > 0:
            actualizadas.append({"tabla": tabla, "email": correo_norm, "count": cursor.rowcount})
    return actualizadas

# ============================================================================
# DECORADORES
# ============================================================================

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Debes iniciar sesión primero', 'error')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def bloquear_si_es_gero(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if usuario_actual_nombre() == 'gero':
            flash('Tu cuenta solo tiene acceso a tus secciones asignadas', 'error')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

def bloquear_si_es_matias(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if es_solo_matias():
            flash('Tu cuenta solo tiene acceso a Correos Inbox Matías y Cuentas Ranked Ready Matías', 'error')
            return redirect(url_for('correos_matias'))
        return f(*args, **kwargs)
    return decorated_function

def solo_correos_inbox_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if es_solo_correos_inbox():
            flash('Tu cuenta solo tiene acceso a Correos Inbox', 'error')
            return redirect(url_for('correos_inbox'))
        return f(*args, **kwargs)
    return decorated_function

def permiso_gero_secciones_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not puede_ver_secciones_gero():
            flash('No tienes permiso para acceder a esta sección', 'error')
            return _redirigir_usuario_restringido()
        return f(*args, **kwargs)
    return decorated_function

def permiso_matias_secciones_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not puede_ver_secciones_matias():
            flash('No tienes permiso para acceder a esta sección', 'error')
            return _redirigir_usuario_restringido()
        return f(*args, **kwargs)
    return decorated_function

def permiso_inbox_comprados_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not puede_ver_inbox_comprados():
            flash('Solo milcao y el administrador pueden ver esta sección', 'error')
            return _redirigir_usuario_restringido()
        return f(*args, **kwargs)
    return decorated_function

def permiso_ic_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not puede_ver_seccion_ic():
            flash('No tienes permiso para acceder a esta sección', 'error')
            return _redirigir_usuario_restringido()
        return f(*args, **kwargs)
    return decorated_function

def permiso_consultas_eldorado_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not puede_ver_consultas_eldorado():
            flash('No tienes permiso para acceder a esta sección', 'error')
            return _redirigir_usuario_restringido()
        return f(*args, **kwargs)
    return decorated_function

# ============================================================================
# RUTAS DE AUTENTICACIÓN
# ============================================================================

@app.route('/')
def index():
    if 'user_id' in session:
        if es_solo_correos_inbox():
            return redirect(url_for('correos_inbox'))
        if es_solo_matias():
            return redirect(url_for('correos_matias'))
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        usuario = verificar_login(username, password)
        if usuario:
            session.permanent = True
            session['user_id'] = int(usuario['id'])
            session['username'] = (usuario['nombre_usuario'] or '').strip().lower()
            session['nombre_completo'] = usuario['nombre_completo']
            session['es_admin'] = bool(usuario['es_admin'])
            limpiar_perspectiva_sesion()
            flash(f'¡Bienvenido, {usuario["nombre_completo"]}!', 'success')
            if usuario_actual_nombre() == 'xhariz':
                return redirect(url_for('correos_inbox'))
            if usuario_actual_nombre() == 'matias':
                return redirect(url_for('correos_matias'))
            return redirect(url_for('dashboard'))
        flash('Usuario o contraseña incorrectos', 'error')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Sesión cerrada exitosamente', 'success')
    return redirect(url_for('login'))

@app.route('/cambiar-contrasena', methods=['GET', 'POST'])
@login_required
def cambiar_contrasena():
    if request.method == 'POST':
        password_actual = request.form.get('password_actual') or ''
        nueva_password = request.form.get('nueva_password') or ''

        usuario = verificar_login(session.get('username', ''), password_actual)
        if not usuario:
            flash('Contraseña actual incorrecta', 'error')
            return redirect(url_for('cambiar_contrasena'))

        conexion = crear_conexion()
        if not conexion:
            flash('Error al conectar con la base de datos', 'error')
            return redirect(url_for('cambiar_contrasena'))
        cursor = conexion.cursor()
        try:
            nuevo_hash = hash_password(nueva_password)
            cursor.execute("UPDATE usuarios SET password_hash = ? WHERE id = ?", (nuevo_hash, session['user_id']))
            conexion.commit()
            flash('Contraseña actualizada correctamente', 'success')
            return _redirigir_usuario_restringido()
        finally:
            cursor.close()
            conexion.close()
    return render_template('cambiar_contrasena.html')

# ============================================================================
# RUTAS PRINCIPALES, DASHBOARD Y SECCIONES PERSONALIZADAS
# ============================================================================

@app.route('/dashboard')
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def dashboard():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return render_template(
            'dashboard.html',
            es_gero=False,
            es_milcao=False,
            es_admin_vista=es_admin_o_krefard(),
            usuarios_lista=[],
            usuario_inspeccionado=None,
            secciones_custom=[],
            puede_ver_gero=False,
            puede_ver_matias=False,
            puede_ver_comprados=False,
            puede_ver_ic=False,
            mis_boosteos_count=0,
            ganancia_boosteos=0.0,
            ganancia_cuentas_vendidas=0.0,
            ganancia_cuentas_50_50=0.0,
            ganancia_cuentas_milcao=0.0,
            ganancia_ranked_ic=0.0,
            total_ganado=0.0,
        )

    cursor = conexion.cursor()
    usuarios_fallback = []
    try:
        username = usuario_actual_nombre()
        es_admin_vista = es_admin_o_krefard()

        target_user_id, target_username, usuario_inspeccionado, usuarios_lista = resolver_usuario_objetivo(
            cursor, permitir_query=True
        )
        usuarios_fallback = usuarios_lista

        es_gero = (target_username == 'gero')
        es_milcao = (target_username == 'milcao')

        cursor.execute("SELECT COUNT(*) as total FROM boosteos WHERE usuario_id = ?", (target_user_id,))
        mis_stats = cursor.fetchone()
        mis_boosteos_count = int(mis_stats['total'] or 0) if mis_stats else 0

        resumen = calcular_resumen_ganancias(cursor, target_user_id, target_username)
        secciones_custom = cargar_secciones_custom(cursor, username)

        return render_template(
            'dashboard.html',
            es_gero=es_gero,
            es_milcao=es_milcao,
            es_admin_vista=es_admin_vista,
            usuarios_lista=usuarios_lista,
            usuario_inspeccionado=usuario_inspeccionado,
            secciones_custom=secciones_custom,
            puede_ver_gero=puede_ver_secciones_gero(),
            puede_ver_matias=puede_ver_secciones_matias(),
            puede_ver_comprados=puede_ver_inbox_comprados(),
            puede_ver_ic=puede_ver_seccion_ic(),
            mis_boosteos_count=mis_boosteos_count,
            ganancia_boosteos=resumen['saldo_boosteos'],
            ganancia_cuentas_vendidas=resumen['saldo_cuentas_vendidas'],
            ganancia_cuentas_50_50=resumen['cuentas_50_50'],
            ganancia_cuentas_milcao=resumen['cuentas_solo_milcao'],
            ganancia_ranked_ic=resumen['ranked_ic_vendidas_total'],
            total_ganado=resumen['total_ganado'],
        )
    except Exception as e:
        print(f"Error en dashboard: {e}")
        traceback.print_exc()
        limpiar_perspectiva_sesion()
        flash(f'Error al cargar el dashboard: {e}', 'error')
        if not usuarios_fallback and es_admin_o_krefard():
            try:
                cursor.execute("SELECT id, nombre_usuario, nombre_completo, es_admin FROM usuarios ORDER BY id ASC")
                usuarios_fallback = cursor.fetchall()
            except Exception:
                usuarios_fallback = []
        return render_template(
            'dashboard.html',
            es_gero=False,
            es_milcao=False,
            es_admin_vista=es_admin_o_krefard(),
            usuarios_lista=usuarios_fallback,
            usuario_inspeccionado=None,
            secciones_custom=[],
            puede_ver_gero=False,
            puede_ver_matias=False,
            puede_ver_comprados=False,
            puede_ver_ic=False,
            mis_boosteos_count=0,
            ganancia_boosteos=0.0,
            ganancia_cuentas_vendidas=0.0,
            ganancia_cuentas_50_50=0.0,
            ganancia_cuentas_milcao=0.0,
            ganancia_ranked_ic=0.0,
            total_ganado=0.0,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/dashboard/bloque/<bloque>')
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def dashboard_bloque(bloque):
    bloque = (bloque or '').strip().lower()
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if bloque == 'gero':
            if not puede_ver_secciones_gero():
                flash('No tienes permiso para ver este bloque', 'error')
                return redirect(url_for('dashboard'))
            tarjetas = [
                {
                    'titulo': 'Correos Gero',
                    'descripcion': 'Bandeja de correos asignados a Gero.',
                    'icono': 'fas fa-envelope-open-text',
                    'bg': 'bg-danger',
                    'text_icon': 'text-white',
                    'btn': 'btn-danger',
                    'btn_texto': 'Abrir Correos Gero',
                    'url': url_for('correos_gero'),
                    'contador': _contar_tabla(cursor, 'correos_gero'),
                },
                {
                    'titulo': 'Cuentas Ranked Gero',
                    'descripcion': 'Inventario de cuentas ranked vinculadas a Gero.',
                    'icono': 'fas fa-gamepad',
                    'bg': 'bg-warning',
                    'text_icon': 'text-dark',
                    'btn': 'btn-warning text-dark',
                    'btn_texto': 'Ver Ranked Gero',
                    'url': url_for('cuentas_ranked_gero'),
                    'contador': _contar_tabla(cursor, 'cuentas_ranked_gero'),
                },
            ]
            return render_template(
                'dashboard_bloque.html',
                bloque_titulo='1. Gero',
                bloque_subtitulo='Correos y cuentas ranked vinculados a Gero.',
                tarjetas=tarjetas,
            )

        if bloque == 'matias':
            if not puede_ver_secciones_matias():
                flash('No tienes permiso para ver este bloque', 'error')
                return redirect(url_for('dashboard'))
            tarjetas = [
                {
                    'titulo': 'Correos Inbox Matías',
                    'descripcion': 'Bandeja de correos asignados a Matías.',
                    'icono': 'fas fa-envelope-open-text',
                    'bg': 'bg-danger',
                    'text_icon': 'text-white',
                    'btn': 'btn-danger',
                    'btn_texto': 'Abrir Inbox Matías',
                    'url': url_for('correos_matias'),
                    'contador': _contar_tabla(cursor, 'correos_matias'),
                },
                {
                    'titulo': 'Cuentas Ranked Ready Matías',
                    'descripcion': 'Inventario de cuentas ranked ready de Matías (sin ventas).',
                    'icono': 'fas fa-shield-alt',
                    'bg': 'bg-warning',
                    'text_icon': 'text-dark',
                    'btn': 'btn-warning text-dark',
                    'btn_texto': 'Ver Ranked Matías',
                    'url': url_for('cuentas_ranked_matias'),
                    'contador': _contar_tabla(cursor, 'cuentas_ranked_matias'),
                },
            ]
            return render_template(
                'dashboard_bloque.html',
                bloque_titulo='Matías',
                bloque_subtitulo='Solo Correos Inbox y Cuentas Ranked Ready de Matías.',
                tarjetas=tarjetas,
            )

        if bloque == 'milcao':
            if not puede_ver_seccion_ic():
                flash('No tienes permiso para ver este bloque', 'error')
                return redirect(url_for('dashboard'))
            tarjetas = [
                {
                    'titulo': 'Correos Inbox Comprados',
                    'descripcion': 'Bandeja exclusiva para enviar a Cuentas Ranked IC.',
                    'icono': 'fas fa-box-open',
                    'bg': 'bg-success',
                    'text_icon': 'text-white',
                    'btn': 'btn-outline-success',
                    'btn_texto': 'Abrir Comprados',
                    'url': url_for('correos_inbox_comprados'),
                    'contador': _contar_tabla(cursor, 'correos_inbox_comprados'),
                },
                {
                    'titulo': 'Cuentas Ranked IC',
                    'descripcion': 'Cuentas ranked listas para enviar a Ventas Milcao.',
                    'icono': 'fas fa-shield-alt',
                    'bg': 'bg-warning',
                    'text_icon': 'text-dark',
                    'btn': 'btn-warning text-dark',
                    'btn_texto': 'Ver Ranked IC',
                    'url': url_for('cuentas_ranked_ic'),
                    'contador': _contar_tabla(cursor, 'cuentas_ranked_ic'),
                },
                {
                    'titulo': 'Cuentas para Vender (Milcao)',
                    'descripcion': 'Ventas 100% Milcao (sin división de 2).',
                    'icono': 'fas fa-tags',
                    'bg': 'bg-success',
                    'text_icon': 'text-white',
                    'btn': 'btn-success',
                    'btn_texto': 'Ver Ventas Milcao',
                    'url': url_for('cuentas_vender_milcao'),
                    'contador': _contar_tabla(cursor, 'cuentas_venta_milcao'),
                },
            ]
            return render_template(
                'dashboard_bloque.html',
                bloque_titulo='2. Inbox Comprados (IC)',
                bloque_subtitulo='Flujo completo de compras, Ranked IC y ventas 100% Milcao.',
                tarjetas=tarjetas,
            )

        if bloque == 'general':
            tarjetas = [
                {
                    'titulo': 'Correos Inbox',
                    'descripcion': 'Bandeja general y conversión a Ranked Ready.',
                    'icono': 'fas fa-envelope',
                    'bg': 'bg-danger',
                    'text_icon': 'text-white',
                    'btn': 'btn-danger',
                    'btn_texto': 'Abrir Inbox',
                    'url': url_for('correos_inbox'),
                    'contador': _contar_tabla(cursor, 'correos_inbox'),
                },
                {
                    'titulo': 'Cuentas Ranked Ready',
                    'descripcion': 'Inventario general de cuentas competitivas.',
                    'icono': 'fas fa-shield-alt',
                    'bg': 'bg-warning',
                    'text_icon': 'text-dark',
                    'btn': 'btn-warning text-dark',
                    'btn_texto': 'Ver Cuentas',
                    'url': url_for('cuentas_ranked_ready'),
                    'contador': _contar_tabla(cursor, 'cuentas_ranked'),
                },
                {
                    'titulo': 'Cuentas para Vender',
                    'descripcion': 'Catálogo general (reparto 50/50).',
                    'icono': 'fas fa-tags',
                    'bg': 'bg-secondary',
                    'text_icon': 'text-white',
                    'btn': 'btn-secondary',
                    'btn_texto': 'Ver Catálogo',
                    'url': url_for('cuentas_vender'),
                    'contador': _contar_tabla(cursor, 'cuentas_venta'),
                },
                {
                    'titulo': 'Registrar Boosteo',
                    'descripcion': 'Agrega un nuevo boosteo al sistema.',
                    'icono': 'fas fa-plus',
                    'bg': 'bg-primary',
                    'text_icon': 'text-white',
                    'btn': 'btn-primary',
                    'btn_texto': '+ Registrar',
                    'url': url_for('registrar_boosteo'),
                    'contador': None,
                },
                {
                    'titulo': 'Mis Boosteos',
                    'descripcion': 'Tu historial personal de boosteos.',
                    'icono': 'fas fa-list',
                    'bg': 'bg-success',
                    'text_icon': 'text-white',
                    'btn': 'btn-success',
                    'btn_texto': 'Ver Míos',
                    'url': url_for('mis_boosteos'),
                    'contador': _contar_tabla(cursor, 'boosteos'),
                },
                {
                    'titulo': 'Todos los Boosteos',
                    'descripcion': 'Historial completo del equipo.',
                    'icono': 'fas fa-folder-open',
                    'bg': 'bg-info',
                    'text_icon': 'text-white',
                    'btn': 'btn-info text-white',
                    'btn_texto': 'Ver Todos',
                    'url': url_for('todos_boosteos'),
                    'contador': _contar_tabla(cursor, 'boosteos'),
                },
            ]
            return render_template(
                'dashboard_bloque.html',
                bloque_titulo='3. General y Boosteos',
                bloque_subtitulo='Inventario general, correos inbox y registro de boosteos.',
                tarjetas=tarjetas,
            )

        flash('Bloque no encontrado', 'error')
        return redirect(url_for('dashboard'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/admin/secciones', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def admin_secciones():
    if not es_admin_o_krefard():
        flash('Solo el administrador puede gestionar secciones personalizadas', 'error')
        return redirect(url_for('dashboard'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            accion = (request.form.get('accion') or 'crear_seccion').strip()

            if accion == 'crear_seccion':
                titulo = (request.form.get('titulo') or '').strip()
                descripcion = (request.form.get('descripcion') or '').strip()
                color = (request.form.get('color') or 'primary').strip()
                try:
                    orden = int(request.form.get('orden') or 0)
                except ValueError:
                    orden = 0
                visible_milcao = 1 if request.form.get('visible_milcao') else 0
                visible_gero = 1 if request.form.get('visible_gero') else 0

                if not titulo:
                    flash('El título de la sección es obligatorio', 'error')
                    return redirect(url_for('admin_secciones'))

                cursor.execute(
                    """
                    INSERT INTO secciones_custom
                    (titulo, descripcion, color, orden, visible_milcao, visible_gero, creado_por)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (titulo, descripcion, color, orden, visible_milcao, visible_gero, session.get('username'))
                )
                conexion.commit()
                flash('Sección creada correctamente', 'success')

            elif accion == 'agregar_link':
                seccion_id = int(request.form.get('seccion_id'))
                titulo = (request.form.get('item_titulo') or '').strip()
                url_destino = (request.form.get('url_destino') or '').strip()
                icono = (request.form.get('icono') or 'fas fa-link').strip()

                if not url_destino.startswith('/'):
                    flash('La URL interna debe empezar con "/" (ej: /cuentas-ranked-ic)', 'error')
                    return redirect(url_for('admin_secciones'))

                cursor.execute(
                    """
                    INSERT INTO secciones_custom_items (seccion_id, titulo, url_destino, icono)
                    VALUES (?, ?, ?, ?)
                    """,
                    (seccion_id, titulo, url_destino, icono)
                )
                conexion.commit()
                flash('Acceso agregado a la sección', 'success')

            elif accion == 'eliminar_item':
                item_id = int(request.form.get('item_id'))
                cursor.execute("DELETE FROM secciones_custom_items WHERE id = ?", (item_id,))
                conexion.commit()
                flash('Acceso eliminado de la sección', 'success')

            elif accion == 'eliminar_seccion':
                seccion_id = int(request.form.get('seccion_id'))
                cursor.execute("DELETE FROM secciones_custom_items WHERE seccion_id = ?", (seccion_id,))
                cursor.execute("DELETE FROM secciones_custom WHERE id = ?", (seccion_id,))
                conexion.commit()
                flash('Sección eliminada', 'success')

            return redirect(url_for('admin_secciones'))

        secciones = cargar_secciones_custom(cursor, 'krefard')
        rutas_disponibles = [
            ('Dashboard', '/dashboard'),
            ('Registrar Boosteo', '/registrar'),
            ('Mis Boosteos', '/mis-boosteos'),
            ('Todos los Boosteos', '/todos-boosteos'),
            ('Cuentas Ranked Ready', '/cuentas-ranked-ready'),
            ('Correos Inbox', '/correos-inbox'),
            ('Cuentas para Vender', '/cuentas-vender'),
            ('Correos Gero', '/correos-gero'),
            ('Cuentas Ranked Gero', '/cuentas-ranked-gero'),
            ('Correos Inbox Matías', '/correos-matias'),
            ('Cuentas Ranked Ready Matías', '/cuentas-ranked-matias'),
            ('Correos Inbox Comprados', '/correos-inbox-comprados'),
            ('Cuentas Ranked IC', '/cuentas-ranked-ic'),
            ('Cuentas para Vender (Milcao)', '/cuentas-vender-milcao'),
            ('Historial y Retiros', '/historial-ganancias'),
        ]
        return render_template('admin_secciones.html', secciones=secciones, rutas_disponibles=rutas_disponibles)
    finally:
        cursor.close()
        conexion.close()

@app.route('/historial-ganancias')
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def historial_ganancias():
    filtro = request.args.get('filtro', 'todos')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        target_user_id, target_username, usuario_inspeccionado, _ = resolver_usuario_objetivo(cursor)
        resumen = calcular_resumen_ganancias(cursor, target_user_id, target_username)

        cursor.execute(
            """
            SELECT id, nombre_cliente, precio, rango_inicio, rango_final, fecha_registro, notas, completado
            FROM boosteos
            WHERE usuario_id = ?
            ORDER BY fecha_registro DESC
            """,
            (target_user_id,)
        )
        boosteos_lista = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, titulo, rango, precio, estado, descripcion, fecha_publicacion
            FROM cuentas_venta
            WHERE estado = 'Vendida'
            ORDER BY fecha_publicacion DESC
            """
        )
        cuentas_vendidas_lista = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, titulo, rango, precio, estado, descripcion, fecha_publicacion
            FROM cuentas_venta_milcao
            WHERE estado = 'Vendida'
            ORDER BY fecha_publicacion DESC
            """
        )
        cuentas_vendidas_milcao = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, monto, origen, usuario_origen, detalle, fecha_transferencia
            FROM transferencias_ganancias
            WHERE LOWER(usuario_destino) = LOWER(?)
            ORDER BY fecha_transferencia DESC
            """,
            (target_username,)
        )
        transferencias_lista = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, monto_total, descuento_boosteos, descuento_cuentas, fuentes, fecha_retiro
            FROM retiros_ganancias
            WHERE usuario_id = ?
            ORDER BY fecha_retiro DESC
            """,
            (target_user_id,)
        )
        retiros_lista = cursor.fetchall()

        return render_template(
            'historial_ganancias.html',
            filtro=filtro,
            resumen=resumen,
            boosteos=boosteos_lista,
            cuentas_vendidas=cuentas_vendidas_lista,
            cuentas_vendidas_milcao=cuentas_vendidas_milcao,
            transferencias=transferencias_lista,
            retiros=retiros_lista,
            username=target_username,
            usuario_inspeccionado=usuario_inspeccionado,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/retirar-ganancias', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def retirar_ganancias():
    try:
        monto = float(request.form.get('monto', 0.0) or 0.0)
    except ValueError:
        monto = 0.0

    fuentes = request.form.getlist('fuentes')
    if monto <= 0:
        flash('Ingresa un monto mayor a 0 para retirar', 'error')
        return redirect(url_for('historial_ganancias'))

    if not fuentes:
        flash('Debes seleccionar al menos una fuente (Boosteos o Cuentas Vendidas)', 'error')
        return redirect(url_for('historial_ganancias'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('historial_ganancias'))
    cursor = conexion.cursor()
    try:
        target_user_id, target_username, _, _ = resolver_usuario_objetivo(cursor)
        resumen = calcular_resumen_ganancias(cursor, target_user_id, target_username)

        usar_b = 'boosteos' in fuentes
        usar_c = 'cuentas_vendidas' in fuentes

        disp_b = resumen['saldo_boosteos'] if usar_b else 0.0
        disp_c = resumen['saldo_cuentas_vendidas'] if usar_c else 0.0
        disponible_sel = disp_b + disp_c

        if monto > disponible_sel + 1e-6:
            flash(f'El monto (${monto:.2f}) supera el saldo disponible en las fuentes elegidas (${disponible_sel:.2f})', 'error')
            return redirect(url_for('historial_ganancias'))

        desc_b = 0.0
        desc_c = 0.0

        if usar_b and usar_c:
            mitad = monto / 2.0
            if disp_b >= mitad and disp_c >= mitad:
                desc_b = mitad
                desc_c = mitad
            elif disp_b < mitad:
                desc_b = disp_b
                desc_c = min(disp_c, monto - desc_b)
            else:
                desc_c = disp_c
                desc_b = min(disp_b, monto - desc_c)
        elif usar_b:
            desc_b = monto
        elif usar_c:
            desc_c = monto

        monto_real = desc_b + desc_c
        fuentes_texto = " + ".join(
            [("Boosteos" if f == "boosteos" else "Cuentas Vendidas") for f in fuentes]
        )

        cursor.execute(
            """
            INSERT INTO retiros_ganancias (usuario_id, monto_total, descuento_boosteos, descuento_cuentas, fuentes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (target_user_id, monto_real, desc_b, desc_c, fuentes_texto)
        )
        conexion.commit()
        flash(
            f'Retiro de ${monto_real:.2f} registrado para {target_username} (Boosteos: -${desc_b:.2f} | Cuentas Vendidas: -${desc_c:.2f})',
            'success'
        )
        return redirect(url_for('historial_ganancias'))
    finally:
        cursor.close()
        conexion.close()

# ============================================================================
# RUTAS DE BOOSTEOS
# ============================================================================

@app.route('/registrar', methods=['GET', 'POST'], endpoint='registrar_boosteo')
@app.route('/registrar-boosteo', methods=['GET', 'POST'], endpoint='registrar')
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def registrar_boosteo():
    if request.method == 'POST':
        nombre_cliente = request.form.get('nombre_cliente')
        precio = request.form.get('precio')
        rango_inicio = request.form.get('rango_inicio')
        rango_final = request.form.get('rango_final')
        notas = request.form.get('notas', '')
        completado = 1 if request.form.get('completado') == '1' or request.form.get('completado') else 0

        conexion = crear_conexion()
        if not conexion:
            return redirect(url_for('registrar_boosteo'))
        cursor = conexion.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO boosteos (usuario_id, nombre_cliente, precio, rango_inicio, rango_final, notas, completado)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session['user_id'], nombre_cliente, precio, rango_inicio, rango_final, notas, completado)
            )
            conexion.commit()
            flash('¡Boosteo registrado exitosamente!', 'success')
            return redirect(url_for('mis_boosteos'))
        finally:
            cursor.close()
            conexion.close()
    return render_template('registrar.html')

@app.route('/editar/<int:boosteo_id>', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_boosteo(boosteo_id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('mis_boosteos'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM boosteos WHERE id = ?", (boosteo_id,))
        boosteo = cursor.fetchone()
        if not boosteo or (boosteo['usuario_id'] != session['user_id'] and not es_admin_o_krefard()):
            flash('No tienes permiso para editar este registro', 'error')
            return redirect(url_for('mis_boosteos'))
        if request.method == 'POST':
            nombre_cliente = request.form.get('nombre_cliente')
            precio = request.form.get('precio')
            rango_inicio = request.form.get('rango_inicio')
            rango_final = request.form.get('rango_final')
            notas = request.form.get('notas', '')
            completado = 1 if request.form.get('completado') == '1' or request.form.get('completado') else 0
            cursor.execute(
                """
                UPDATE boosteos
                SET nombre_cliente=?, precio=?, rango_inicio=?, rango_final=?, notas=?, completado=?
                WHERE id=?
                """,
                (nombre_cliente, precio, rango_inicio, rango_final, notas, completado, boosteo_id)
            )
            conexion.commit()
            flash('¡Registro actualizado!', 'success')
            return redirect(url_for('mis_boosteos'))
        return render_template('editar.html', boosteo=boosteo)
    finally:
        cursor.close()
        conexion.close()

@app.route('/eliminar/<int:boosteo_id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_boosteo(boosteo_id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('mis_boosteos'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT usuario_id FROM boosteos WHERE id = ?", (boosteo_id,))
        boosteo = cursor.fetchone()

        if not boosteo:
            flash('El registro no existe', 'error')
        elif es_admin_o_krefard() or boosteo['usuario_id'] == session['user_id']:
            cursor.execute("DELETE FROM boosteos WHERE id = ?", (boosteo_id,))
            conexion.commit()
            flash('Registro eliminado correctamente', 'success')
        else:
            flash('No tienes permiso para eliminar este registro', 'error')

        return redirect(request.referrer or url_for('mis_boosteos'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/mis-boosteos')
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def mis_boosteos():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        target_user_id, target_username, usuario_inspeccionado, _ = resolver_usuario_objetivo(cursor)
        cursor.execute('SELECT * FROM boosteos WHERE usuario_id = ? ORDER BY fecha_registro DESC', (target_user_id,))
        boosteos = cursor.fetchall()
        total = sum(float(b['precio']) for b in boosteos)
        return render_template(
            'mis_boosteos.html',
            boosteos=boosteos,
            total=total,
            username=target_username,
            usuario_inspeccionado=usuario_inspeccionado,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/todos-boosteos')
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def todos_boosteos():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            """
            SELECT b.*, u.nombre_usuario as usuario_handle, u.nombre_completo as usuario
            FROM boosteos b
            JOIN usuarios u ON b.usuario_id = u.id
            ORDER BY b.fecha_registro DESC
            """
        )
        boosteos = cursor.fetchall()
        total = sum(float(b['precio']) for b in boosteos)

        cursor.execute(
            """
            SELECT
                u.id,
                u.nombre_usuario as handle,
                u.nombre_completo as nombre,
                COUNT(b.id) as cantidad,
                COALESCE(SUM(b.precio), 0) as total_monto
            FROM usuarios u
            INNER JOIN boosteos b ON b.usuario_id = u.id
            GROUP BY u.id, u.nombre_usuario, u.nombre_completo
            HAVING COUNT(b.id) > 0
            ORDER BY total_monto DESC, cantidad DESC
            """
        )
        resumen_boosteadores = cursor.fetchall()

        return render_template(
            'todos_boosteos.html',
            boosteos=boosteos,
            total=total,
            resumen_boosteadores=resumen_boosteadores,
        )
    finally:
        cursor.close()
        conexion.close()

# ============================================================================
# SECCIÓN 1: CUENTAS RANKED READY (GENERAL)
# ============================================================================

@app.route('/cuentas-ranked-ready', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_ranked_ready():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo_cuenta = request.form.get('correo_cuenta')
            password_cuenta = request.form.get('password_cuenta')
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'No Usada')
            notas_ingresadas = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'Anónimo')
            notas_finales = notas_ingresadas if notas_ingresadas else f"Subido por: {usuario_actual}"

            cursor.execute(
                """
                INSERT INTO cuentas_ranked (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
                VALUES (?, ?, '', ?, ?, ?)
                """,
                (correo_cuenta, password_cuenta, precio, estado, notas_finales)
            )
            conexion.commit()
            flash('Cuenta Ranked registrada correctamente', 'success')
            return redirect(url_for('cuentas_ranked_ready'))

        filtro_usuario = (request.args.get('usuario') or '').strip()

        cursor.execute('SELECT * FROM cuentas_ranked ORDER BY fecha_creacion DESC')
        todas_cuentas = cursor.fetchall()

        cursor.execute('SELECT nombre_usuario FROM usuarios ORDER BY id ASC')
        usuarios_db = [row['nombre_usuario'] for row in cursor.fetchall()]

        total_cuentas = len(todas_cuentas)
        total_vendidas = sum(1 for c in todas_cuentas if c['estado'] == 'Vendida')
        total_no_vendidas = sum(1 for c in todas_cuentas if c['estado'] != 'Vendida')
        total_precio_activo = sum(float(c['precio'] or 0.0) for c in todas_cuentas if c['estado'] != 'Vendida')
        conteos_usuarios = calcular_conteos_por_usuario(todas_cuentas, 'notas', usuarios_db)

        if filtro_usuario:
            cuentas = [
                c for c in todas_cuentas
                if (extraer_usuario_de_nota(c['notas'], usuarios_db) or '').lower() == filtro_usuario.lower()
            ]
        else:
            cuentas = todas_cuentas

        return render_template(
            'cuentas_ranked_ready.html',
            cuentas=cuentas,
            filtro_usuario=filtro_usuario,
            total_precio_activo=total_precio_activo,
            total_cuentas=total_cuentas,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas,
            conteos_usuarios=conteos_usuarios
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-ranked-ready/editar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_cuenta_ranked(id):
    correo_cuenta = request.form.get('correo_cuenta')
    password_cuenta = request.form.get('password_cuenta')
    precio = _parse_precio(request.form.get('precio'), 0.0)
    estado = request.form.get('estado', 'No Usada')
    notas = (request.form.get('notas') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ready'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            "UPDATE cuentas_ranked SET usuario_cuenta = ?, password_cuenta = ?, precio = ?, estado = ?, notas = ? WHERE id = ?",
            (correo_cuenta, password_cuenta, precio, estado, notas, id)
        )
        conexion.commit()
        flash('Cuenta actualizada correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ready'))

@app.route('/cuentas-ranked-ready/transferir-masivo', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def transferir_masivo_ranked():
    ids_seleccionados = request.form.getlist('seleccionados')
    destino = (request.form.get('destino_transferir') or 'venta').strip().lower()
    user_actual = usuario_actual_nombre()

    if not ids_seleccionados:
        flash('Debes seleccionar al menos una cuenta para transferir', 'error')
        return redirect(url_for('cuentas_ranked_ready'))

    if destino == 'gero':
        flash('Ya no se transfieren cuentas a Gero desde Ranked Ready', 'error')
        return redirect(url_for('cuentas_ranked_ready'))

    if user_actual not in ('milcao', 'pache', 'krefard', 'admin') and not es_admin_o_krefard():
        flash('No tienes permiso para transferir cuentas de Ranked Ready a Ventas', 'error')
        return redirect(url_for('cuentas_ranked_ready'))

    rango = (request.form.get('rango') or '').strip()
    precio_raw = (request.form.get('precio') or '').replace(',', '.').strip()
    usuario_opcional = (request.form.get('usuario_opcional') or '').strip()

    if not rango:
        flash('Debes indicar el rango para transferir a Ventas', 'error')
        return redirect(url_for('cuentas_ranked_ready'))

    try:
        precio = float(precio_raw)
        if precio < 0:
            raise ValueError()
    except ValueError:
        flash('Debes indicar un precio válido para transferir a Ventas', 'error')
        return redirect(url_for('cuentas_ranked_ready'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ready'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for cuenta_id in ids_seleccionados:
            cursor.execute("SELECT * FROM cuentas_ranked WHERE id = ?", (cuenta_id,))
            c = cursor.fetchone()
            if not c:
                continue
            nota_base = (c['notas'] or '').strip()
            partes_desc = []
            if usuario_opcional:
                partes_desc.append(f"Usuario: {usuario_opcional}")
            if nota_base:
                partes_desc.append(nota_base)
            descripcion = " | ".join(partes_desc)

            cursor.execute(
                """
                INSERT INTO cuentas_venta (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, 'Por Vender', ?)
                """,
                (c['usuario_cuenta'], c['password_cuenta'] or '', rango, precio, descripcion)
            )
            cursor.execute("DELETE FROM cuentas_ranked WHERE id = ?", (cuenta_id,))
            contador += 1

        conexion.commit()
        flash(f'{contador} cuenta(s) transferida(s) a Cuentas para Vender', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ready'))

@app.route('/cuentas-ranked-ready/estado/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_ranked(id):
    nuevo_estado = request.form.get('estado')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ready'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_ranked SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
        return redirect(url_for('cuentas_ranked_ready'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-ranked-ready/eliminar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_ranked(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ready'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_ranked WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta eliminada del inventario', 'success')
        return redirect(url_for('cuentas_ranked_ready'))
    finally:
        cursor.close()
        conexion.close()

# ============================================================================
# SECCIÓN 2: CORREOS INBOX Y CONVERSIÓN RANKED (GENERAL)
# ============================================================================

@app.route('/correos-inbox', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
def correos_inbox():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo = request.form.get('correo')
            password_correo = request.form.get('password_correo')
            proveedor = request.form.get('proveedor', 'inbox.eu')
            notas_usuario = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'Anónimo')
            notas_finales = notas_usuario if notas_usuario else f"Subido por: {usuario_actual}"

            cursor.execute(
                """
                INSERT INTO correos_inbox (correo, password_correo, proveedor, notas)
                VALUES (?, ?, ?, ?)
                """,
                (correo, password_correo, proveedor, notas_finales)
            )
            conexion.commit()
            flash('Correo registrado con éxito', 'success')
            return redirect(url_for('correos_inbox'))

        filtro_usuario = (request.args.get('usuario') or '').strip()

        cursor.execute('SELECT * FROM correos_inbox ORDER BY fecha_registro DESC')
        todos_correos = cursor.fetchall()

        cursor.execute('SELECT nombre_usuario FROM usuarios ORDER BY id ASC')
        usuarios_db = [row['nombre_usuario'] for row in cursor.fetchall()]

        cursor.execute('SELECT usuario_cuenta, estado FROM cuentas_ranked')
        estados_ranked = {}
        for row in cursor.fetchall():
            clave = (row['usuario_cuenta'] or '').strip().lower()
            if row['estado'] == 'Vendida':
                estados_ranked[clave] = 'Vendida'
            elif clave not in estados_ranked:
                estados_ranked[clave] = row['estado']

        total_correos = len(todos_correos)
        total_vendidas = 0
        for item in todos_correos:
            correo_key = (item['correo'] or '').strip().lower()
            nota_low = (item['notas'] or '').lower()
            if estados_ranked.get(correo_key) == 'Vendida' or 'vendida' in nota_low:
                total_vendidas += 1

        total_no_vendidas = total_correos - total_vendidas
        conteos_usuarios = calcular_conteos_por_usuario(todos_correos, 'notas', usuarios_db)

        if filtro_usuario:
            correos = [
                c for c in todos_correos
                if (extraer_usuario_de_nota(c['notas'], usuarios_db) or '').lower() == filtro_usuario.lower()
            ]
        else:
            correos = todos_correos

        return render_template(
            'correos_inbox.html',
            correos=correos,
            filtro_usuario=filtro_usuario,
            total_correos=total_correos,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas,
            conteos_usuarios=conteos_usuarios
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/correos-inbox/editar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_correo_inbox(id):
    correo = request.form.get('correo')
    password_correo = request.form.get('password_correo')
    proveedor = request.form.get('proveedor', 'inbox.eu')
    notas = (request.form.get('notas') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            "UPDATE correos_inbox SET correo = ?, password_correo = ?, proveedor = ?, notas = ? WHERE id = ?",
            (correo, password_correo, proveedor, notas, id)
        )
        conexion.commit()
        flash('Correo actualizado correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox'))

@app.route('/correos-inbox/transferir-masivo', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def transferir_masivo_correos():
    ids_seleccionados = request.form.getlist('seleccionados')
    destino = request.form.get('destino_transferir', 'comprados')

    if not ids_seleccionados:
        flash('Debes seleccionar al menos un correo para transferir', 'error')
        return redirect(url_for('correos_inbox'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for correo_id in ids_seleccionados:
            cursor.execute("SELECT * FROM correos_inbox WHERE id = ?", (correo_id,))
            c = cursor.fetchone()
            if not c:
                continue
            if destino == 'gero':
                cursor.execute(
                    "INSERT INTO correos_gero (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
                    (c['correo'], c['password_correo'], c['proveedor'], c['notas'])
                )
            elif destino == 'matias':
                cursor.execute(
                    "INSERT INTO correos_matias (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
                    (c['correo'], c['password_correo'], c['proveedor'], c['notas'])
                )
            else:
                cursor.execute(
                    "INSERT INTO correos_inbox_comprados (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
                    (c['correo'], c['password_correo'], c['proveedor'], c['notas'])
                )
            cursor.execute("DELETE FROM correos_inbox WHERE id = ?", (correo_id,))
            contador += 1

        conexion.commit()
        if destino == 'gero':
            nombre_dest = 'Correos Gero'
        elif destino == 'matias':
            nombre_dest = 'Correos Inbox Matías'
        else:
            nombre_dest = 'Correos Inbox Comprados'
        flash(f'{contador} correo(s) transferido(s) a {nombre_dest}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox'))

@app.route('/correos-inbox/eliminar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_correo_inbox(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM correos_inbox WHERE id = ?", (id,))
        conexion.commit()
        flash('Correo eliminado del listado', 'success')
        return redirect(url_for('correos_inbox'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/correos-inbox/a-ranked/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def convertir_correo_ranked(id):
    precio = _parse_precio(request.form.get('precio_ranked'), 0.0)
    usuario_actual = session.get('username', 'Anónimo')

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))

    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM correos_inbox WHERE id = ?", (id,))
        correo_obj = cursor.fetchone()

        if correo_obj:
            nota_base = (correo_obj['notas'] or '').strip()
            if f"subido por: {usuario_actual.lower()}" in nota_base.lower():
                nota_final = nota_base
            elif nota_base:
                nota_final = f"{nota_base} (Subido por: {usuario_actual})"
            else:
                nota_final = f"Subido por: {usuario_actual}"

            cursor.execute(
                """
                INSERT INTO cuentas_ranked (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
                VALUES (?, ?, '', ?, 'No Usada', ?)
                """,
                (correo_obj['correo'], correo_obj['password_correo'], precio, nota_final)
            )
            cursor.execute("DELETE FROM correos_inbox WHERE id = ?", (id,))
            conexion.commit()
            flash('¡Cuenta movida a Ranked Ready con éxito!', 'success')
        else:
            flash('El correo no existe', 'error')
    except Exception as e:
        flash(f'Error al convertir cuenta: {e}', 'error')
    finally:
        cursor.close()
        conexion.close()

    return redirect(url_for('correos_inbox'))

@app.route('/correos-inbox/convertir-masivo', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def convertir_masivo_ranked():
    ids_seleccionados = request.form.getlist('seleccionados')
    precio_general = _parse_precio(request.form.get('precio_general'), 0.0)
    usuario_actual = session.get('username', 'Anónimo')

    if not ids_seleccionados:
        flash('No seleccionaste ningún correo', 'error')
        return redirect(url_for('correos_inbox'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox'))

    cursor = conexion.cursor()
    try:
        contador = 0
        for correo_id in ids_seleccionados:
            cursor.execute("SELECT * FROM correos_inbox WHERE id = ?", (correo_id,))
            correo_obj = cursor.fetchone()
            if correo_obj:
                nota_base = (correo_obj['notas'] or '').strip()
                if f"subido por: {usuario_actual.lower()}" in nota_base.lower():
                    nota_final = nota_base
                elif nota_base:
                    nota_final = f"{nota_base} (Subido por: {usuario_actual})"
                else:
                    nota_final = f"Subido por: {usuario_actual}"

                cursor.execute(
                    """
                    INSERT INTO cuentas_ranked (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
                    VALUES (?, ?, '', ?, 'No Usada', ?)
                    """,
                    (correo_obj['correo'], correo_obj['password_correo'], precio_general, nota_final)
                )
                cursor.execute("DELETE FROM correos_inbox WHERE id = ?", (correo_id,))
                contador += 1

        conexion.commit()
        flash(f'¡{contador} cuentas movidas a Ranked Ready con éxito por {usuario_actual}!', 'success')
    except Exception as e:
        flash(f'Error en la conversión masiva: {e}', 'error')
    finally:
        cursor.close()
        conexion.close()

    return redirect(url_for('correos_inbox'))

# ============================================================================
# SECCIONES NUEVAS: CORREOS GERO, CUENTAS RANKED GERO, MATÍAS Y COMPRADOS / IC
# ============================================================================

@app.route('/correos-gero', methods=['GET', 'POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def correos_gero():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo = request.form.get('correo')
            password_correo = request.form.get('password_correo')
            proveedor = request.form.get('proveedor', 'inbox.eu')
            notas_usuario = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'gero')
            notas_finales = notas_usuario if notas_usuario else f"Subido por: {usuario_actual}"

            cursor.execute(
                "INSERT INTO correos_gero (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
                (correo, password_correo, proveedor, notas_finales)
            )
            conexion.commit()
            flash('Correo registrado con éxito', 'success')
            return redirect(url_for('correos_gero'))

        cursor.execute('SELECT * FROM correos_gero ORDER BY fecha_registro DESC')
        correos = cursor.fetchall()

        cursor.execute('SELECT usuario_cuenta, estado FROM cuentas_ranked_gero')
        estados_ranked = {}
        for row in cursor.fetchall():
            clave = (row['usuario_cuenta'] or '').strip().lower()
            if row['estado'] == 'Vendida':
                estados_ranked[clave] = 'Vendida'
            elif clave not in estados_ranked:
                estados_ranked[clave] = row['estado']

        total_correos = len(correos)
        total_vendidas = sum(
            1 for item in correos
            if estados_ranked.get((item['correo'] or '').strip().lower()) == 'Vendida'
            or 'vendida' in (item['notas'] or '').lower()
        )
        total_no_vendidas = total_correos - total_vendidas

        return render_template(
            'correos_gero.html',
            correos=correos,
            total_correos=total_correos,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/correos-gero/a-ranked/<int:id>', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def convertir_correo_gero_ranked(id):
    precio = _parse_precio(request.form.get('precio_ranked'), 0.0)
    usuario_actual = session.get('username', 'gero')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM correos_gero WHERE id = ?", (id,))
        correo_obj = cursor.fetchone()
        if correo_obj:
            nota_base = (correo_obj['notas'] or '').strip()
            nota_final = nota_base if nota_base else f"Subido por: {usuario_actual}"
            cursor.execute(
                "INSERT INTO cuentas_ranked_gero (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, 'No Usada', ?)",
                (correo_obj['correo'], correo_obj['password_correo'], precio, nota_final)
            )
            cursor.execute("DELETE FROM correos_gero WHERE id = ?", (id,))
            conexion.commit()
            flash('Cuenta movida a Ranked Ready Gero', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_gero'))

@app.route('/correos-gero/convertir-masivo', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def convertir_masivo_gero_ranked():
    ids_seleccionados = request.form.getlist('seleccionados')
    precio_general = _parse_precio(request.form.get('precio_general'), 0.0)
    usuario_actual = session.get('username', 'gero')

    if not ids_seleccionados:
        flash('No seleccionaste ningún correo', 'error')
        return redirect(url_for('correos_gero'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_gero'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for correo_id in ids_seleccionados:
            cursor.execute("SELECT * FROM correos_gero WHERE id = ?", (correo_id,))
            correo_obj = cursor.fetchone()
            if correo_obj:
                nota_base = (correo_obj['notas'] or '').strip()
                nota_final = nota_base if nota_base else f"Subido por: {usuario_actual}"
                cursor.execute(
                    "INSERT INTO cuentas_ranked_gero (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, 'No Usada', ?)",
                    (correo_obj['correo'], correo_obj['password_correo'], precio_general, nota_final)
                )
                cursor.execute("DELETE FROM correos_gero WHERE id = ?", (correo_id,))
                contador += 1
        conexion.commit()
        flash(f'{contador} cuentas movidas a Ranked Ready Gero', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_gero'))

@app.route('/correos-gero/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_correo_gero(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM correos_gero WHERE id = ?", (id,))
        conexion.commit()
        flash('Correo eliminado', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_gero'))

@app.route('/cuentas-ranked-gero', methods=['GET', 'POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_ranked_gero():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo_cuenta = request.form.get('correo_cuenta')
            password_cuenta = request.form.get('password_cuenta')
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'No Usada')
            notas_ingresadas = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'gero')
            notas_finales = notas_ingresadas if notas_ingresadas else f"Subido por: {usuario_actual}"

            cursor.execute(
                "INSERT INTO cuentas_ranked_gero (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, ?, ?)",
                (correo_cuenta, password_cuenta, precio, estado, notas_finales)
            )
            conexion.commit()
            flash('Cuenta registrada correctamente', 'success')
            return redirect(url_for('cuentas_ranked_gero'))

        cursor.execute('SELECT * FROM cuentas_ranked_gero ORDER BY fecha_creacion DESC')
        cuentas = cursor.fetchall()

        total_cuentas = len(cuentas)
        total_vendidas = sum(1 for c in cuentas if c['estado'] == 'Vendida')
        total_no_vendidas = sum(1 for c in cuentas if c['estado'] != 'Vendida')
        total_precio_activo = sum(float(c['precio'] or 0.0) for c in cuentas if c['estado'] != 'Vendida')

        return render_template(
            'cuentas_ranked_gero.html',
            cuentas=cuentas,
            total_precio_activo=total_precio_activo,
            total_cuentas=total_cuentas,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-ranked-gero/editar/<int:id>', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_cuenta_ranked_gero(id):
    correo_cuenta = (request.form.get('correo_cuenta') or '').strip()
    password_cuenta = (request.form.get('password_cuenta') or '').strip()
    precio = _parse_precio(request.form.get('precio'), 0.0)
    estado = request.form.get('estado', 'No Usada')
    notas = (request.form.get('notas') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            "UPDATE cuentas_ranked_gero SET usuario_cuenta = ?, password_cuenta = ?, precio = ?, estado = ?, notas = ? WHERE id = ?",
            (correo_cuenta, password_cuenta, precio, estado, notas, id)
        )
        conexion.commit()
        flash('Cuenta Gero actualizada correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_gero'))

@app.route('/cuentas-ranked-gero/transferir-masivo', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def transferir_masivo_ranked_gero():
    ids_seleccionados = request.form.getlist('seleccionados')
    destino = (request.form.get('destino_transferir') or 'venta_gero').strip().lower()

    if not ids_seleccionados:
        flash('Debes seleccionar al menos una cuenta para transferir', 'error')
        return redirect(url_for('cuentas_ranked_gero'))

    if destino != 'venta_gero':
        flash('Solo se permite transferir a Cuentas para Vender Gero', 'error')
        return redirect(url_for('cuentas_ranked_gero'))

    rango = (request.form.get('rango') or '').strip()
    precio_raw = (request.form.get('precio') or '').replace(',', '.').strip()
    usuario_opcional = (request.form.get('usuario_opcional') or '').strip()

    if not rango:
        flash('Debes indicar el rango para transferir a Cuentas para Vender Gero', 'error')
        return redirect(url_for('cuentas_ranked_gero'))

    try:
        precio = float(precio_raw)
        if precio < 0:
            raise ValueError()
    except ValueError:
        flash('Debes indicar un precio válido', 'error')
        return redirect(url_for('cuentas_ranked_gero'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_gero'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for cuenta_id in ids_seleccionados:
            cursor.execute("SELECT * FROM cuentas_ranked_gero WHERE id = ?", (cuenta_id,))
            c = cursor.fetchone()
            if not c:
                continue
            nota_base = (c['notas'] or '').strip()
            partes_desc = []
            if usuario_opcional:
                partes_desc.append(f"Usuario: {usuario_opcional}")
            if nota_base:
                partes_desc.append(nota_base)
            descripcion = " | ".join(partes_desc)

            cursor.execute(
                """
                INSERT INTO cuentas_venta_gero (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, 'Por Vender', ?)
                """,
                (c['usuario_cuenta'], c['password_cuenta'] or '', rango, precio, descripcion)
            )
            cursor.execute("DELETE FROM cuentas_ranked_gero WHERE id = ?", (cuenta_id,))
            contador += 1

        conexion.commit()
        flash(f'{contador} cuenta(s) transferida(s) a Cuentas para Vender Gero', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_gero'))

@app.route('/cuentas-ranked-gero/estado/<int:id>', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_ranked_gero(id):
    nuevo_estado = request.form.get('estado')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_ranked_gero SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_gero'))

@app.route('/cuentas-ranked-gero/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_gero_secciones_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_ranked_gero(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_ranked_gero WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta eliminada', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_gero'))

# --- SECCIÓN MATÍAS (SOLO CORREOS INBOX + CUENTAS RANKED READY; SIN VENTAS) ---

@app.route('/correos-matias', methods=['GET', 'POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def correos_matias():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return _redirigir_usuario_restringido()
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo = request.form.get('correo')
            password_correo = request.form.get('password_correo')
            proveedor = request.form.get('proveedor', 'inbox.eu')
            notas_usuario = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'matias')
            notas_finales = notas_usuario if notas_usuario else f"Subido por: {usuario_actual}"

            cursor.execute(
                "INSERT INTO correos_matias (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
                (correo, password_correo, proveedor, notas_finales)
            )
            conexion.commit()
            flash('Correo registrado en Inbox Matías', 'success')
            return redirect(url_for('correos_matias'))

        cursor.execute('SELECT * FROM correos_matias ORDER BY fecha_registro DESC')
        correos = cursor.fetchall()

        cursor.execute('SELECT usuario_cuenta, estado FROM cuentas_ranked_matias')
        estados_ranked = {}
        for row in cursor.fetchall():
            clave = (row['usuario_cuenta'] or '').strip().lower()
            if row['estado'] == 'Vendida':
                estados_ranked[clave] = 'Vendida'
            elif clave not in estados_ranked:
                estados_ranked[clave] = row['estado']

        total_correos = len(correos)
        total_vendidas = sum(
            1 for item in correos
            if estados_ranked.get((item['correo'] or '').strip().lower()) == 'Vendida'
            or 'vendida' in (item['notas'] or '').lower()
        )
        total_no_vendidas = total_correos - total_vendidas

        return render_template(
            'correos_matias.html',
            correos=correos,
            total_correos=total_correos,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas,
            es_solo_matias=es_solo_matias(),
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/correos-matias/a-ranked/<int:id>', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def convertir_correo_matias_ranked(id):
    precio = _parse_precio(request.form.get('precio_ranked'), 0.0)
    usuario_actual = session.get('username', 'matias')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_matias'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM correos_matias WHERE id = ?", (id,))
        correo_obj = cursor.fetchone()
        if correo_obj:
            nota_base = (correo_obj['notas'] or '').strip()
            nota_final = nota_base if nota_base else f"Subido por: {usuario_actual}"
            cursor.execute(
                "INSERT INTO cuentas_ranked_matias (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, 'No Usada', ?)",
                (correo_obj['correo'], correo_obj['password_correo'], precio, nota_final)
            )
            cursor.execute("DELETE FROM correos_matias WHERE id = ?", (id,))
            conexion.commit()
            flash('Cuenta movida a Ranked Ready Matías', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_matias'))

@app.route('/correos-matias/convertir-masivo', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def convertir_masivo_matias_ranked():
    ids_seleccionados = request.form.getlist('seleccionados')
    precio_general = _parse_precio(request.form.get('precio_general'), 0.0)
    usuario_actual = session.get('username', 'matias')

    if not ids_seleccionados:
        flash('No seleccionaste ningún correo', 'error')
        return redirect(url_for('correos_matias'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_matias'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for correo_id in ids_seleccionados:
            cursor.execute("SELECT * FROM correos_matias WHERE id = ?", (correo_id,))
            correo_obj = cursor.fetchone()
            if correo_obj:
                nota_base = (correo_obj['notas'] or '').strip()
                nota_final = nota_base if nota_base else f"Subido por: {usuario_actual}"
                cursor.execute(
                    "INSERT INTO cuentas_ranked_matias (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, 'No Usada', ?)",
                    (correo_obj['correo'], correo_obj['password_correo'], precio_general, nota_final)
                )
                cursor.execute("DELETE FROM correos_matias WHERE id = ?", (correo_id,))
                contador += 1
        conexion.commit()
        flash(f'{contador} cuenta(s) movida(s) a Ranked Ready Matías', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_matias'))

@app.route('/correos-matias/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def eliminar_correo_matias(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_matias'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM correos_matias WHERE id = ?", (id,))
        conexion.commit()
        flash('Correo eliminado', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_matias'))

@app.route('/cuentas-ranked-matias', methods=['GET', 'POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def cuentas_ranked_matias():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return _redirigir_usuario_restringido()
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo_cuenta = request.form.get('correo_cuenta')
            password_cuenta = request.form.get('password_cuenta')
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'No Usada')
            notas_ingresadas = (request.form.get('notas') or '').strip()
            usuario_actual = session.get('username', 'matias')
            notas_finales = notas_ingresadas if notas_ingresadas else f"Subido por: {usuario_actual}"

            cursor.execute(
                "INSERT INTO cuentas_ranked_matias (usuario_cuenta, password_cuenta, nivel, precio, estado, notas) VALUES (?, ?, '', ?, ?, ?)",
                (correo_cuenta, password_cuenta, precio, estado, notas_finales)
            )
            conexion.commit()
            flash('Cuenta registrada correctamente', 'success')
            return redirect(url_for('cuentas_ranked_matias'))

        cursor.execute('SELECT * FROM cuentas_ranked_matias ORDER BY fecha_creacion DESC')
        cuentas = cursor.fetchall()

        total_cuentas = len(cuentas)
        total_vendidas = sum(1 for c in cuentas if c['estado'] == 'Vendida')
        total_no_vendidas = sum(1 for c in cuentas if c['estado'] != 'Vendida')
        total_precio_activo = sum(float(c['precio'] or 0.0) for c in cuentas if c['estado'] != 'Vendida')
        ganancia_eldorado = total_precio_activo * 0.90

        return render_template(
            'cuentas_ranked_matias.html',
            cuentas=cuentas,
            total_precio_activo=total_precio_activo,
            ganancia_eldorado=ganancia_eldorado,
            total_cuentas=total_cuentas,
            total_vendidas=total_vendidas,
            total_no_vendidas=total_no_vendidas,
            es_solo_matias=es_solo_matias(),
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-ranked-matias/actualizar-precios', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def actualizar_precios_ranked_matias():
    accion = (request.form.get('accion_precio') or 'seleccionadas').strip().lower()
    nuevo_precio = _parse_precio(request.form.get('nuevo_precio'), -1.0)
    ids_seleccionados = request.form.getlist('seleccionados')

    if nuevo_precio < 0:
        flash('Ingresa un precio válido (0 o mayor)', 'error')
        return redirect(url_for('cuentas_ranked_matias'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_matias'))
    cursor = conexion.cursor()
    try:
        if accion == 'todas':
            cursor.execute("UPDATE cuentas_ranked_matias SET precio = ?", (nuevo_precio,))
            conexion.commit()
            flash(f'Precio actualizado a ${nuevo_precio:.2f} en todas las cuentas de Matías', 'success')
        else:
            if not ids_seleccionados:
                flash('Debes seleccionar al menos una cuenta para cambiar su precio', 'error')
                return redirect(url_for('cuentas_ranked_matias'))
            placeholders = ','.join(['?'] * len(ids_seleccionados))
            cursor.execute(
                f"UPDATE cuentas_ranked_matias SET precio = ? WHERE id IN ({placeholders})",
                [nuevo_precio] + ids_seleccionados
            )
            conexion.commit()
            flash(f'Precio actualizado a ${nuevo_precio:.2f} en {len(ids_seleccionados)} cuenta(s) seleccionada(s)', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_matias'))

@app.route('/cuentas-ranked-matias/editar/<int:id>', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def editar_cuenta_ranked_matias(id):
    correo_cuenta = (request.form.get('correo_cuenta') or '').strip()
    password_cuenta = (request.form.get('password_cuenta') or '').strip()
    precio = _parse_precio(request.form.get('precio'), 0.0)
    estado = request.form.get('estado', 'No Usada')
    notas = (request.form.get('notas') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_matias'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            "UPDATE cuentas_ranked_matias SET usuario_cuenta = ?, password_cuenta = ?, precio = ?, estado = ?, notas = ? WHERE id = ?",
            (correo_cuenta, password_cuenta, precio, estado, notas, id)
        )
        conexion.commit()
        flash('Cuenta Matías actualizada correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_matias'))

@app.route('/cuentas-ranked-matias/estado/<int:id>', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def cambiar_estado_cuenta_ranked_matias(id):
    nuevo_estado = request.form.get('estado')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_matias'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_ranked_matias SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_matias'))

@app.route('/cuentas-ranked-matias/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_matias_secciones_required
@solo_correos_inbox_required
def eliminar_cuenta_ranked_matias(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_matias'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_ranked_matias WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta eliminada', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_matias'))

@app.route('/correos-inbox-comprados', methods=['GET', 'POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def correos_inbox_comprados():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo = request.form.get('correo')
            password_correo = request.form.get('password_correo')
            proveedor = request.form.get('proveedor', 'inbox.eu')
            notas = (request.form.get('notas') or '').strip() or f"Comprado por: {session.get('username')}"

            cursor.execute(
                "INSERT INTO correos_inbox_comprados (correo, password_correo, proveedor, notas, es_problema) VALUES (?, ?, ?, ?, 0)",
                (correo, password_correo, proveedor, notas)
            )
            conexion.commit()
            flash('Correo comprado registrado', 'success')
            return redirect(url_for('correos_inbox_comprados'))

        cursor.execute('SELECT * FROM correos_inbox_comprados ORDER BY fecha_registro DESC')
        todos_comprados = cursor.fetchall()
        correos_buenos = [c for c in todos_comprados if (c['es_problema'] or 0) == 0]
        correos_problemas = [c for c in todos_comprados if (c['es_problema'] or 0) == 1]
        return render_template(
            'correos_inbox_comprados.html',
            correos=correos_buenos,
            correos_problemas=correos_problemas,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/correos-inbox-comprados/toggle-problema/<int:id>', methods=['POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def toggle_problema_correo_comprado(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox_comprados'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT es_problema FROM correos_inbox_comprados WHERE id = ?", (id,))
        row = cursor.fetchone()
        if not row:
            flash('El correo no existe', 'error')
            return redirect(url_for('correos_inbox_comprados'))

        nuevo_estado = 0 if (row['es_problema'] or 0) == 1 else 1
        cursor.execute(
            "UPDATE correos_inbox_comprados SET es_problema = ? WHERE id = ?",
            (nuevo_estado, id)
        )
        conexion.commit()
        if nuevo_estado == 1:
            flash('Correo movido a "Correos con Problemas"', 'warning')
        else:
            flash('Correo devuelto a "Correos Buenos"', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox_comprados'))

@app.route('/correos-inbox-comprados/editar-nota/<int:id>', methods=['POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_nota_correo_comprado(id):
    nota = (request.form.get('notas') or '').strip()
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox_comprados'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE correos_inbox_comprados SET notas = ? WHERE id = ?", (nota, id))
        conexion.commit()
        flash('Nota actualizada en correo comprado', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox_comprados'))

@app.route('/correos-inbox-comprados/a-ranked-ic/<int:id>', methods=['POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def enviar_correo_comprado_ranked_ic(id):
    precio = _parse_precio(request.form.get('precio_ranked'), 0.0)
    nota_extra = (request.form.get('notas') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox_comprados'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM correos_inbox_comprados WHERE id = ?", (id,))
        correo_obj = cursor.fetchone()
        if not correo_obj:
            flash('El correo comprado no existe', 'error')
            return redirect(url_for('correos_inbox_comprados'))

        partes_nota = []
        nota_base = _limpiar_notas_ranked_ic(correo_obj['notas'])
        if nota_base:
            partes_nota.append(nota_base)
        if nota_extra:
            partes_nota.append(nota_extra)
        notas_finales = " | ".join(partes_nota)

        cursor.execute(
            """
            INSERT INTO cuentas_ranked_ic (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
            VALUES (?, ?, '', ?, 'No Usada', ?)
            """,
            (correo_obj['correo'], correo_obj['password_correo'], precio, notas_finales)
        )
        cursor.execute("DELETE FROM correos_inbox_comprados WHERE id = ?", (id,))
        conexion.commit()
        flash('Correo comprado enviado a Cuentas Ranked IC', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox_comprados'))

@app.route('/correos-inbox-comprados/enviar-masivo-ranked-ic', methods=['POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def enviar_masivo_comprados_ranked_ic():
    ids_seleccionados = request.form.getlist('seleccionados')
    precio_general = _parse_precio(request.form.get('precio_general'), 0.0)
    nota_extra = (request.form.get('notas_extra') or '').strip()

    if not ids_seleccionados:
        flash('No seleccionaste ningún correo comprado', 'error')
        return redirect(url_for('correos_inbox_comprados'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox_comprados'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for correo_id in ids_seleccionados:
            cursor.execute("SELECT * FROM correos_inbox_comprados WHERE id = ?", (correo_id,))
            correo_obj = cursor.fetchone()
            if not correo_obj:
                continue

            partes_nota = []
            nota_base = _limpiar_notas_ranked_ic(correo_obj['notas'])
            if nota_base:
                partes_nota.append(nota_base)
            if nota_extra:
                partes_nota.append(nota_extra)
            notas_finales = " | ".join(partes_nota)

            cursor.execute(
                """
                INSERT INTO cuentas_ranked_ic (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
                VALUES (?, ?, '', ?, 'No Usada', ?)
                """,
                (correo_obj['correo'], correo_obj['password_correo'], precio_general, notas_finales)
            )
            cursor.execute("DELETE FROM correos_inbox_comprados WHERE id = ?", (correo_id,))
            contador += 1

        conexion.commit()
        flash(f'{contador} correo(s) comprado(s) enviado(s) a Cuentas Ranked IC', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox_comprados'))

@app.route('/correos-inbox-comprados/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_inbox_comprados_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_correo_comprado(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('correos_inbox_comprados'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM correos_inbox_comprados WHERE id = ?", (id,))
        conexion.commit()
        flash('Correo comprado eliminado', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('correos_inbox_comprados'))

@app.route('/cuentas-ranked-ic', methods=['GET', 'POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_ranked_ic():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            correo_cuenta = (request.form.get('correo_cuenta') or '').strip()
            password_cuenta = (request.form.get('password_cuenta') or '').strip()
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'No Usada')
            notas = _limpiar_notas_ranked_ic(request.form.get('notas'))

            cursor.execute(
                """
                INSERT INTO cuentas_ranked_ic (usuario_cuenta, password_cuenta, nivel, precio, estado, notas)
                VALUES (?, ?, '', ?, ?, ?)
                """,
                (correo_cuenta, password_cuenta, precio, estado, notas)
            )
            conexion.commit()
            flash('Cuenta Ranked IC registrada', 'success')
            return redirect(url_for('cuentas_ranked_ic'))

        cursor.execute('SELECT * FROM cuentas_ranked_ic ORDER BY fecha_creacion DESC')
        cuentas_raw = cursor.fetchall()
        cuentas = []
        for c in cuentas_raw:
            c_dict = dict(c)
            c_dict['notas'] = _limpiar_notas_ranked_ic(c['notas'])
            cuentas.append(c_dict)

        total_precio_activo = sum(float(c['precio'] or 0.0) for c in cuentas if c['estado'] != 'Vendida')
        ganancia_eldorado = total_precio_activo * 0.90

        return render_template(
            'cuentas_ranked_ic.html',
            cuentas=cuentas,
            total_precio_activo=total_precio_activo,
            ganancia_eldorado=ganancia_eldorado
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-ranked-ic/actualizar-precios', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def actualizar_precios_ranked_ic():
    accion = (request.form.get('accion_precio') or 'seleccionadas').strip().lower()
    nuevo_precio = _parse_precio(request.form.get('nuevo_precio'), -1.0)
    ids_seleccionados = request.form.getlist('seleccionados')

    if nuevo_precio < 0:
        flash('Ingresa un precio válido (0 o mayor)', 'error')
        return redirect(url_for('cuentas_ranked_ic'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ic'))
    cursor = conexion.cursor()
    try:
        if accion == 'todas':
            cursor.execute("UPDATE cuentas_ranked_ic SET precio = ?", (nuevo_precio,))
            conexion.commit()
            flash(f'Precio actualizado a ${nuevo_precio:.2f} en todas las cuentas Ranked IC', 'success')
        else:
            if not ids_seleccionados:
                flash('Debes seleccionar al menos una cuenta para cambiar su precio', 'error')
                return redirect(url_for('cuentas_ranked_ic'))
            placeholders = ','.join(['?'] * len(ids_seleccionados))
            cursor.execute(
                f"UPDATE cuentas_ranked_ic SET precio = ? WHERE id IN ({placeholders})",
                [nuevo_precio] + ids_seleccionados
            )
            conexion.commit()
            flash(f'Precio actualizado a ${nuevo_precio:.2f} en {len(ids_seleccionados)} cuenta(s) seleccionada(s)', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ic'))

@app.route('/cuentas-ranked-ic/a-venta-milcao/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def enviar_cuenta_ic_a_venta_milcao(id):
    rango = (request.form.get('rango') or '').strip()
    descripcion_extra = (request.form.get('descripcion') or '').strip()

    if not rango:
        flash('Debes indicar el rango para publicar en Ventas Milcao', 'error')
        return redirect(url_for('cuentas_ranked_ic'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ic'))
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT * FROM cuentas_ranked_ic WHERE id = ?", (id,))
        cuenta = cursor.fetchone()
        if not cuenta:
            flash('La cuenta Ranked IC no existe', 'error')
            return redirect(url_for('cuentas_ranked_ic'))

        precio_form = request.form.get('precio')
        precio = _parse_precio(precio_form, float(cuenta['precio'] or 0.0))

        _, nota_base_limpia = _extraer_pass_y_notas_venta(
            cuenta['usuario_cuenta'], cuenta['password_cuenta'], cuenta['notas']
        )
        partes = []
        if nota_base_limpia:
            partes.append(nota_base_limpia)
        if descripcion_extra:
            partes.append(descripcion_extra)
        descripcion = " | ".join(partes)

        cursor.execute(
            """
            INSERT INTO cuentas_venta_milcao (titulo, password_cuenta, rango, precio, estado, descripcion)
            VALUES (?, ?, ?, ?, 'Por Vender', ?)
            """,
            (cuenta['usuario_cuenta'], cuenta['password_cuenta'] or '', rango, precio, descripcion)
        )
        cursor.execute("DELETE FROM cuentas_ranked_ic WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta Ranked IC enviada a Cuentas para Vender (Milcao)', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ic'))

@app.route('/cuentas-ranked-ic/enviar-masivo-venta-milcao', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def enviar_masivo_ic_a_venta_milcao():
    ids_seleccionados = request.form.getlist('seleccionados')
    rango_general = (request.form.get('rango_general') or '').strip()
    precio_general_raw = (request.form.get('precio_general') or '').strip()

    if not ids_seleccionados:
        flash('No seleccionaste ninguna cuenta Ranked IC', 'error')
        return redirect(url_for('cuentas_ranked_ic'))

    if not rango_general:
        flash('Debes indicar el rango para enviar a Ventas Milcao', 'error')
        return redirect(url_for('cuentas_ranked_ic'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ic'))
    cursor = conexion.cursor()
    try:
        contador = 0
        for cuenta_id in ids_seleccionados:
            cursor.execute("SELECT * FROM cuentas_ranked_ic WHERE id = ?", (cuenta_id,))
            cuenta = cursor.fetchone()
            if not cuenta:
                continue

            if precio_general_raw:
                precio = _parse_precio(precio_general_raw, float(cuenta['precio'] or 0.0))
            else:
                precio = float(cuenta['precio'] or 0.0)

            _, descripcion = _extraer_pass_y_notas_venta(
                cuenta['usuario_cuenta'], cuenta['password_cuenta'], cuenta['notas']
            )

            cursor.execute(
                """
                INSERT INTO cuentas_venta_milcao (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, 'Por Vender', ?)
                """,
                (cuenta['usuario_cuenta'], cuenta['password_cuenta'] or '', rango_general, precio, descripcion)
            )
            cursor.execute("DELETE FROM cuentas_ranked_ic WHERE id = ?", (cuenta_id,))
            contador += 1

        conexion.commit()
        flash(f'{contador} cuenta(s) Ranked IC enviada(s) a Cuentas para Vender (Milcao)', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ic'))

@app.route('/cuentas-ranked-ic/estado/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_ranked_ic(id):
    nuevo_estado = request.form.get('estado', 'No Usada')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ic'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_ranked_ic SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ic'))

@app.route('/cuentas-ranked-ic/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_ranked_ic(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_ranked_ic'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_ranked_ic WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta Ranked IC eliminada', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_ranked_ic'))

@app.route('/cuentas-vender-milcao', methods=['GET', 'POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_vender_milcao():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            titulo = (request.form.get('titulo') or '').strip()
            password_cuenta = (request.form.get('password_cuenta') or '').strip()
            rango = (request.form.get('rango') or '').strip()
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'Por Vender')
            descripcion = (request.form.get('descripcion') or '').strip()

            cursor.execute(
                """
                INSERT INTO cuentas_venta_milcao (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (titulo, password_cuenta, rango, precio, estado, descripcion)
            )
            conexion.commit()
            flash('Cuenta publicada en Ventas Milcao (100% para ti)', 'success')
            return redirect(url_for('cuentas_vender_milcao'))

        cursor.execute('SELECT * FROM cuentas_venta_milcao ORDER BY fecha_publicacion DESC')
        cuentas_raw = cursor.fetchall()
        cuentas = []
        for c in cuentas_raw:
            pwd_limpia, notas_limpias = _extraer_pass_y_notas_venta(
                c['titulo'], c['password_cuenta'], c['descripcion']
            )
            cuentas.append({
                'id': c['id'],
                'titulo': c['titulo'],
                'password_cuenta': pwd_limpia,
                'password_raw': c['password_cuenta'] or '',
                'rango': c['rango'],
                'precio': c['precio'],
                'estado': c['estado'],
                'descripcion': notas_limpias,
                'descripcion_raw': c['descripcion'] or '',
            })

        saldo_pendiente = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] in ('Por Vender', 'Publicada')
        )
        total_vendido = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] == 'Vendida'
        )
        return render_template(
            'cuentas_vender_milcao.html',
            cuentas=cuentas,
            total_milcao=saldo_pendiente,
            saldo_pendiente=saldo_pendiente,
            total_vendido=total_vendido,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-vender-milcao/editar/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_cuenta_venta_milcao(id):
    titulo = (request.form.get('titulo') or '').strip()
    password_cuenta = (request.form.get('password_cuenta') or '').strip()
    rango = (request.form.get('rango') or '').strip()
    precio = _parse_precio(request.form.get('precio'), 0.0)
    estado = request.form.get('estado', 'Por Vender')
    descripcion = (request.form.get('descripcion') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_milcao'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            """
            UPDATE cuentas_venta_milcao
            SET titulo = ?, password_cuenta = ?, rango = ?, precio = ?, estado = ?, descripcion = ?
            WHERE id = ?
            """,
            (titulo, password_cuenta, rango, precio, estado, descripcion, id)
        )
        conexion.commit()
        flash('Cuenta de Ventas Milcao actualizada', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_milcao'))

@app.route('/cuentas-vender-milcao/estado/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_venta_milcao(id):
    nuevo_estado = request.form.get('estado', 'Por Vender')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_milcao'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_venta_milcao SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_milcao'))

@app.route('/cuentas-vender-milcao/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_ic_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_venta_milcao(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_milcao'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_venta_milcao WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta eliminada de Ventas Milcao', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_milcao'))

# ============================================================================
# SECCIÓN 3: CUENTAS PARA VENDER (GENERAL Y GERO)
# ============================================================================

@app.route('/cuentas-vender', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_vender():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        puede_crear = puede_agregar_cuentas_venta()

        if request.method == 'POST':
            if not puede_crear:
                flash('Solo milcao y pache pueden agregar cuentas en esta sección', 'error')
                return redirect(url_for('cuentas_vender'))

            titulo = (request.form.get('titulo') or '').strip()
            password_cuenta = (request.form.get('password_cuenta') or '').strip()
            rango = (request.form.get('rango') or '').strip()
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'Por Vender')
            descripcion = (request.form.get('descripcion') or '').strip()

            cursor.execute(
                """
                INSERT INTO cuentas_venta (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (titulo, password_cuenta, rango, precio, estado, descripcion)
            )
            conexion.commit()
            flash('Cuenta publicada exitosamente', 'success')
            return redirect(url_for('cuentas_vender'))

        cursor.execute('SELECT * FROM cuentas_venta ORDER BY fecha_publicacion DESC')
        cuentas = cursor.fetchall()

        saldo_pendiente = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] in ('Por Vender', 'Publicada')
        )
        total_vendido = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] == 'Vendida'
        )
        mitad_pendiente = saldo_pendiente / 2.0
        mitad_vendido = total_vendido / 2.0

        return render_template(
            'cuentas_vender.html',
            cuentas=cuentas,
            puede_crear=puede_crear,
            saldo_pendiente=saldo_pendiente,
            total_vendido=total_vendido,
            mitad_pendiente=mitad_pendiente,
            mitad_vendido=mitad_vendido,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-vender/editar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_cuenta_venta(id):
    if not puede_agregar_cuentas_venta():
        flash('No tienes permiso para editar cuentas en esta sección', 'error')
        return redirect(url_for('cuentas_vender'))

    titulo = (request.form.get('titulo') or '').strip()
    password_cuenta = (request.form.get('password_cuenta') or '').strip()
    rango = (request.form.get('rango') or '').strip()
    precio_raw = (request.form.get('precio') or '0').replace(',', '.').strip()
    estado = (request.form.get('estado') or 'Por Vender').strip()
    descripcion = (request.form.get('descripcion') or '').strip()

    try:
        precio = float(precio_raw)
    except ValueError:
        flash('Precio inválido', 'error')
        return redirect(url_for('cuentas_vender'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            """
            UPDATE cuentas_venta
            SET titulo = ?, password_cuenta = ?, rango = ?, precio = ?, estado = ?, descripcion = ?
            WHERE id = ?
            """,
            (titulo, password_cuenta, rango, precio, estado, descripcion, id)
        )
        conexion.commit()
        flash('Cuenta actualizada correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender'))

@app.route('/cuentas-vender/estado/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_venta(id):
    nuevo_estado = request.form.get('estado', 'Por Vender')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_venta SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
        return redirect(url_for('cuentas_vender'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-vender/eliminar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_gero
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_venta(id):
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_venta WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta retirada del catálogo de venta', 'success')
        return redirect(url_for('cuentas_vender'))
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-vender-gero', methods=['GET', 'POST'])
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cuentas_vender_gero():
    if usuario_actual_nombre() != 'gero':
        flash('Esta sección es privada para gero', 'error')
        return redirect(url_for('dashboard'))

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        if request.method == 'POST':
            titulo = (request.form.get('titulo') or '').strip()
            password_cuenta = (request.form.get('password_cuenta') or '').strip()
            rango = (request.form.get('rango') or '').strip()
            precio = _parse_precio(request.form.get('precio'), 0.0)
            estado = request.form.get('estado', 'Por Vender')
            descripcion = (request.form.get('descripcion') or '').strip()

            cursor.execute(
                """
                INSERT INTO cuentas_venta_gero (titulo, password_cuenta, rango, precio, estado, descripcion)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (titulo, password_cuenta, rango, precio, estado, descripcion)
            )
            conexion.commit()
            flash('Cuenta publicada en Cuentas para Vender', 'success')
            return redirect(url_for('cuentas_vender_gero'))

        cursor.execute('SELECT * FROM cuentas_venta_gero ORDER BY fecha_publicacion DESC')
        cuentas = cursor.fetchall()
        saldo_pendiente = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] in ('Por Vender', 'Publicada')
        )
        total_vendido = sum(
            float(c['precio'] or 0.0) for c in cuentas if c['estado'] == 'Vendida'
        )
        return render_template(
            'cuentas_vender_gero.html',
            cuentas=cuentas,
            saldo_pendiente=saldo_pendiente,
            total_vendido=total_vendido,
        )
    finally:
        cursor.close()
        conexion.close()

@app.route('/cuentas-vender-gero/editar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def editar_cuenta_venta_gero(id):
    if usuario_actual_nombre() != 'gero':
        return redirect(url_for('dashboard'))
    titulo = (request.form.get('titulo') or '').strip()
    password_cuenta = (request.form.get('password_cuenta') or '').strip()
    rango = (request.form.get('rango') or '').strip()
    precio = _parse_precio(request.form.get('precio'), 0.0)
    estado = request.form.get('estado', 'Por Vender')
    descripcion = (request.form.get('descripcion') or '').strip()

    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            """
            UPDATE cuentas_venta_gero
            SET titulo = ?, password_cuenta = ?, rango = ?, precio = ?, estado = ?, descripcion = ?
            WHERE id = ?
            """,
            (titulo, password_cuenta, rango, precio, estado, descripcion, id)
        )
        conexion.commit()
        flash('Cuenta actualizada correctamente', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_gero'))

@app.route('/cuentas-vender-gero/estado/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def cambiar_estado_cuenta_venta_gero(id):
    if usuario_actual_nombre() != 'gero':
        return redirect(url_for('dashboard'))
    nuevo_estado = request.form.get('estado', 'Por Vender')
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("UPDATE cuentas_venta_gero SET estado = ? WHERE id = ?", (nuevo_estado, id))
        conexion.commit()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_gero'))

@app.route('/cuentas-vender-gero/eliminar/<int:id>', methods=['POST'])
@login_required
@bloquear_si_es_matias
@solo_correos_inbox_required
def eliminar_cuenta_venta_gero(id):
    if usuario_actual_nombre() != 'gero':
        return redirect(url_for('dashboard'))
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('cuentas_vender_gero'))
    cursor = conexion.cursor()
    try:
        cursor.execute("DELETE FROM cuentas_venta_gero WHERE id = ?", (id,))
        conexion.commit()
        flash('Cuenta eliminada', 'success')
    finally:
        cursor.close()
        conexion.close()
    return redirect(url_for('cuentas_vender_gero'))

# ============================================================================
# API PARA EL BOT (Correos Inbox)
# ============================================================================

@app.route('/guardar-correo-api', methods=['POST'])
def guardar_correo_api():
    conexion = crear_conexion()
    if not conexion:
        return jsonify({"status": "error", "mensaje": "Error de conexión a la BD"}), 500

    cursor = conexion.cursor()
    try:
        correo = request.form.get('correo')
        password_correo = request.form.get('password_correo')
        proveedor = request.form.get('proveedor', 'inbox.eu')
        notas = request.form.get('notas', 'Bot local')

        if not correo or not password_correo:
            return jsonify({"status": "error", "mensaje": "Faltan datos obligatorios"}), 400

        cursor.execute(
            "INSERT INTO correos_inbox (correo, password_correo, proveedor, notas) VALUES (?, ?, ?, ?)",
            (correo, password_correo, proveedor, notas)
        )
        conexion.commit()
        return jsonify({"status": "success", "mensaje": "Correo guardado con éxito"}), 200
    except Exception as e:
        return jsonify({"status": "error", "mensaje": str(e)}), 500
    finally:
        cursor.close()
        conexion.close()

# ============================================================================
# INTEGRACIÓN ELDORADO API
# ============================================================================
eldorado_api = EldoradoSellerAPI()

@app.route('/api/eldorado/status')
@login_required
def eldorado_api_status():
    try:
        info = eldorado_api.test_auth()
        return jsonify(info), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route('/api/eldorado/offers/<offer_id>/secret-details/bulk', methods=['POST'])
@login_required
@permiso_consultas_eldorado_required
def eldorado_bulk_add_secret_details(offer_id):
    body = request.get_json(silent=True) or {}
    raw_lines = (body.get("lines") or "").splitlines()
    start_line = int(body.get("start_line") or 1)
    mark_published = bool(body.get("mark_published", True))

    if not raw_lines:
        return jsonify({"ok": False, "error": "No se enviaron cuentas."}), 400

    conexion = crear_conexion()
    if not conexion:
        return jsonify({"ok": False, "error": "Error al conectar con la base de datos"}), 500

    cursor = conexion.cursor()
    results = []
    ok_count = 0
    err_count = 0
    published_matches = []

    try:
        for offset, line in enumerate(raw_lines):
            idx = start_line + offset
            line = (line or "").strip()
            if not line:
                continue
            if ":" not in line:
                err_count += 1
                results.append({"line": idx, "ok": False, "error": "Formato inválido (usa correo:clave)"})
                continue

            email, password = line.split(":", 1)
            email = email.strip()
            password = password.strip()

            if "@" not in email or not password:
                err_count += 1
                results.append({"line": idx, "email": email, "ok": False, "error": "Correo o clave vacíos/inválidos"})
                continue

            payload = build_secret_details_payload(email, password)
            subido = False
            resp = None
            ultimo_error = ""

            # Reintentos por cuenta si Eldorado responde 429 / quota
            for intento in range(1, 5):
                try:
                    resp = eldorado_api.add_offer_secret_details(offer_id, payload)
                    subido = True
                    break
                except Exception as e:
                    ultimo_error = str(e)
                    err_low = ultimo_error.lower()
                    es_429 = ("429" in err_low) or ("quota" in err_low) or ("calm down" in err_low)
                    if es_429 and intento < 4:
                        time.sleep(8 * intento)
                        continue
                    break

            if subido:
                ok_count += 1
                matched = []
                if mark_published:
                    matched = _marcar_cuenta_publicada_por_correo(cursor, email)
                    if matched:
                        published_matches.extend(matched)
                results.append({
                    "line": idx,
                    "email": email,
                    "ok": True,
                    "published_db": len(matched) > 0,
                    "response": resp,
                })
            else:
                err_count += 1
                is_rate_limit = ("429" in ultimo_error.lower()) or ("quota" in ultimo_error.lower())
                results.append({
                    "line": idx,
                    "email": email,
                    "ok": False,
                    "rate_limited": is_rate_limit,
                    "error": ultimo_error,
                })

            time.sleep(0.8)

        conexion.commit()
    finally:
        cursor.close()
        conexion.close()

    return jsonify({
        "ok": err_count == 0,
        "offer_id": offer_id,
        "added": ok_count,
        "failed": err_count,
        "marked_published": len(published_matches),
        "results": results,
    }), 200

@app.route('/api/eldorado/sync/orders', methods=['POST'])
@login_required
@permiso_consultas_eldorado_required
def eldorado_sync_orders():
    conexion = crear_conexion()
    if not conexion:
        return jsonify({"ok": False, "error": "Error al conectar con la base de datos"}), 500
    cursor = conexion.cursor()
    try:
        data = eldorado_api.list_orders()
        items = _extract_eldorado_items(data)
        count = 0
        marcadas_total = []

        for order in items:
            if not isinstance(order, dict):
                continue
            oid = str(order.get("id") or order.get("orderId") or "").strip()
            if not oid:
                continue

            estado_ord = str(order.get("status") or "").strip()
            cursor.execute(
                """
                INSERT INTO eldorado_orders (
                    eldorado_order_id, buyer_name, game_name, offer_title,
                    status, total_amount, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(eldorado_order_id) DO UPDATE SET
                    buyer_name = excluded.buyer_name,
                    game_name = excluded.game_name,
                    offer_title = excluded.offer_title,
                    status = excluded.status,
                    total_amount = excluded.total_amount,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    oid,
                    order.get("buyerUsername") or order.get("buyer") or "",
                    order.get("gameName") or order.get("game") or "",
                    order.get("offerTitle") or order.get("title") or "",
                    estado_ord,
                    _parse_precio(order.get("totalPrice") or order.get("price"), 0.0),
                    json.dumps(order, ensure_ascii=False),
                    _eldorado_now_iso(),
                ),
            )
            count += 1

            estado_low = estado_ord.lower()
            if any(k in estado_low for k in ("completed", "delivered", "sold", "paid", "finished")):
                for correo_ord in _extraer_correos_de_orden(order):
                    match = _marcar_cuenta_vendida_por_correo(cursor, oid, correo_ord)
                    if match:
                        marcadas_total.append(match)

        cursor.execute(
            """
            INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
            VALUES ('orders', ?, 'ok', NULL)
            ON CONFLICT(entity) DO UPDATE SET
                last_sync_at = excluded.last_sync_at,
                last_status = 'ok',
                last_error = NULL
            """,
            (_eldorado_now_iso(),),
        )
        conexion.commit()
        return jsonify({
            "ok": True,
            "synced_orders": count,
            "auto_marked_sold": marcadas_total,
        }), 200
    except Exception as e:
        cursor.execute(
            """
            INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
            VALUES ('orders', ?, 'error', ?)
            ON CONFLICT(entity) DO UPDATE SET
                last_sync_at = excluded.last_sync_at,
                last_status = 'error',
                last_error = excluded.last_error
            """,
            (_eldorado_now_iso(), str(e)[:500]),
        )
        conexion.commit()
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        cursor.close()
        conexion.close()

@app.route('/api/eldorado/orders/<order_id>/deliver', methods=['POST'])
@login_required
def eldorado_deliver_order(order_id):
    payload = request.get_json(silent=True) or {}
    try:
        res = eldorado_api.deliver_order(order_id, payload)
        return jsonify({"ok": True, "result": res}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

def _extraer_titulo_oferta_eldorado(offer: dict) -> str:
    if not isinstance(offer, dict):
        return ""

    candidatos = [
        offer.get("title"),
        offer.get("offerTitle"),
        offer.get("tradeTitle"),
        offer.get("name"),
        offer.get("displayName"),
        offer.get("heading"),
    ]

    for sub_key in ("offer", "details", "summary", "data", "trade"):
        sub = offer.get(sub_key)
        if isinstance(sub, dict):
            candidatos.extend([
                sub.get("title"),
                sub.get("offerTitle"),
                sub.get("name"),
                sub.get("displayName"),
            ])

    for val in candidatos:
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            for lang in ("es", "en", "default", "value", "text"):
                txt = val.get(lang)
                if isinstance(txt, str) and txt.strip():
                    return txt.strip()

    return ""


@app.route('/api/eldorado/sync/offers', methods=['POST'])
@login_required
def eldorado_sync_offers():
    conexion = crear_conexion()
    if not conexion:
        return jsonify({"ok": False, "error": "Error al conectar con la base de datos"}), 500
    cursor = conexion.cursor()
    try:
        data = eldorado_api.list_offers()
        items = _extract_eldorado_items(data)
        count = 0
        for offer in items:
            if not isinstance(offer, dict):
                continue
            of_id = str(offer.get("id") or offer.get("offerId") or "").strip()
            if not of_id:
                continue

            titulo = str(
                offer.get("offerTitle")
                or offer.get("title")
                or offer.get("name")
                or ""
            ).strip()
            if not titulo:
                juego = str(offer.get("gameCategoryTitle") or offer.get("gameSeoAlias") or "").strip()
                titulo = f"{juego} ({of_id[:8]})".strip() if juego else ""

            precio_raw = (
                offer.get("pricePerUnitInUSD")
                if offer.get("pricePerUnitInUSD") is not None
                else offer.get("pricePerUnit")
                if offer.get("pricePerUnit") is not None
                else offer.get("price")
            )
            stock_raw = (
                offer.get("quantity")
                if offer.get("quantity") is not None
                else offer.get("stock")
                if offer.get("stock") is not None
                else 0
            )
            estado = str(
                offer.get("offerState")
                or offer.get("status")
                or ""
            ).strip()

            cursor.execute(
                """
                INSERT INTO eldorado_offers (
                    eldorado_offer_id, title, price, stock, status, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(eldorado_offer_id) DO UPDATE SET
                    title = excluded.title,
                    price = excluded.price,
                    stock = excluded.stock,
                    status = excluded.status,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    of_id,
                    titulo,
                    _parse_precio(precio_raw, 0.0),
                    int(stock_raw or 0),
                    estado,
                    json.dumps(offer, ensure_ascii=False),
                    _eldorado_now_iso(),
                ),
            )
            count += 1
        cursor.execute(
            """
            INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
            VALUES ('offers', ?, 'ok', NULL)
            ON CONFLICT(entity) DO UPDATE SET
                last_sync_at = excluded.last_sync_at,
                last_status = 'ok',
                last_error = NULL
            """,
            (_eldorado_now_iso(),),
        )
        conexion.commit()
        return jsonify({"ok": True, "synced_offers": count}), 200
    except Exception as e:
        cursor.execute(
            """
            INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
            VALUES ('offers', ?, 'error', ?)
            ON CONFLICT(entity) DO UPDATE SET
                last_sync_at = excluded.last_sync_at,
                last_status = 'error',
                last_error = excluded.last_error
            """,
            (_eldorado_now_iso(), str(e)[:500]),
        )
        conexion.commit()
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        cursor.close()
        conexion.close()
@app.route('/api/eldorado/sync/boosting-requests', methods=['POST'])
@login_required
@permiso_consultas_eldorado_required
def eldorado_sync_boosting_requests():
    conexion = crear_conexion()
    if not conexion:
        return jsonify({"ok": False, "error": "Error al conectar con la base de datos"}), 500
    cursor = conexion.cursor()
    try:
        data = eldorado_api.list_boosting_requests()
        items = _extract_eldorado_items(data)
        count = 0
        for req in items:
            if not isinstance(req, dict):
                continue
            rid = str(
                req.get("id")
                or req.get("boostingRequestId")
                or req.get("requestId")
                or ""
            ).strip()
            if not rid:
                continue
            cursor.execute(
                """
                INSERT INTO eldorado_boosting_requests (
                    request_id, game_name, category_name, title,
                    status, budget, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    game_name = excluded.game_name,
                    category_name = excluded.category_name,
                    title = excluded.title,
                    status = excluded.status,
                    budget = excluded.budget,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    rid,
                    req.get("gameName") or req.get("game") or "",
                    req.get("categoryName") or req.get("category") or "",
                    req.get("title") or req.get("name") or "",
                    req.get("status") or req.get("state") or "",
                    _parse_precio(req.get("price") or req.get("budget"), 0.0),
                    json.dumps(req, ensure_ascii=False),
                    _eldorado_now_iso(),
                ),
            )
            count += 1
        cursor.execute(
            """
            INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
            VALUES ('boosting_requests', ?, 'ok', NULL)
            ON CONFLICT(entity) DO UPDATE SET
                last_sync_at = excluded.last_sync_at,
                last_status = 'ok',
                last_error = NULL
            """,
            (_eldorado_now_iso(),),
        )
        conexion.commit()
        return jsonify({"ok": True, "synced_boosting_requests": count}), 200
    except Exception as e:
        try:
            cursor.execute(
                """
                INSERT INTO eldorado_sync_state (entity, last_sync_at, last_status, last_error)
                VALUES ('boosting_requests', ?, 'error', ?)
                ON CONFLICT(entity) DO UPDATE SET
                    last_sync_at = excluded.last_sync_at,
                    last_status = 'error',
                    last_error = excluded.last_error
                """,
                (_eldorado_now_iso(), str(e)[:500]),
            )
            conexion.commit()
        except Exception:
            pass
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        cursor.close()
        conexion.close()

@app.route('/eldorado/consultas')
@login_required
@permiso_consultas_eldorado_required
def eldorado_consultas():
    conexion = crear_conexion()
    if not conexion:
        flash('Error al conectar con la base de datos', 'error')
        return redirect(url_for('dashboard'))
    cursor = conexion.cursor()
    try:
        cursor.execute(
            """
            SELECT request_id, game_name, category_name, title, status, budget, updated_at
            FROM eldorado_boosting_requests
            ORDER BY updated_at DESC
            """
        )
        consultas = cursor.fetchall()

        cursor.execute(
            """
            SELECT eldorado_offer_id, title, stock, status
            FROM eldorado_offers
            ORDER BY updated_at DESC
            """
        )
        ofertas = cursor.fetchall()

        cursor.execute(
            """
            SELECT entity, last_sync_at, last_status, last_error
            FROM eldorado_sync_state
            WHERE entity = 'boosting_requests'
            """
        )
        sync_state = cursor.fetchone()

        return render_template(
            'eldorado_consultas.html',
            consultas=consultas,
            ofertas=ofertas,
            sync_state=sync_state,
        )
    finally:
        cursor.close()
        conexion.close()

def _extraer_correos_de_secret_details(data) -> list[str]:
    texto = json.dumps(data, ensure_ascii=False)
    return list({
        m.strip().lower()
        for m in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", texto)
    })

@app.route('/api/eldorado/sync/published', methods=['POST'])
@login_required
@permiso_consultas_eldorado_required
def eldorado_sync_published():
    conexion = crear_conexion()
    if not conexion:
        return jsonify({"ok": False, "error": "Error al conectar con la base de datos"}), 500
    cursor = conexion.cursor()
    try:
        cursor.execute("SELECT eldorado_offer_id FROM eldorado_offers")
        ofertas_db = [r["eldorado_offer_id"] for r in cursor.fetchall() if r["eldorado_offer_id"]]

        ofertas_revisadas = 0
        correos_detectados = set()
        actualizaciones = []

        leer_secrets = (
            getattr(eldorado_api, "list_offer_secret_details", None)
            or getattr(eldorado_api, "get_offer_secret_details", None)
        )
        if not callable(leer_secrets):
            return jsonify({
                "ok": False,
                "error": "EldoradoSellerAPI no tiene método de lectura de secret details"
            }), 400

        for offer_id in ofertas_db:
            ofertas_revisadas += 1
            try:
                data = leer_secrets(offer_id)
            except Exception:
                continue
            correos = _extraer_correos_de_secret_details(data)
            for correo in correos:
                correos_detectados.add(correo)
                matches = _marcar_cuenta_publicada_por_correo(cursor, correo)
                if matches:
                    actualizaciones.extend(matches)

        conexion.commit()
        return jsonify({
            "ok": True,
            "ofertas_revisadas": ofertas_revisadas,
            "correos_detectados": len(correos_detectados),
            "marcadas_publicadas": len(actualizaciones),
            "actualizaciones": actualizaciones,
        }), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        cursor.close()
        conexion.close()

# ============================================================================
# INICIALIZACIÓN DE BASE DE DATOS
# ============================================================================

def inicializar_base_datos():
    conexion = crear_conexion()
    if not conexion:
        return
    cursor = conexion.cursor()
    try:
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre_usuario TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                nombre_completo TEXT NOT NULL,
                es_admin BOOLEAN DEFAULT 0
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS boosteos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                nombre_cliente TEXT NOT NULL,
                precio REAL NOT NULL,
                rango_inicio TEXT NOT NULL,
                rango_final TEXT NOT NULL,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                notas TEXT,
                completado BOOLEAN DEFAULT 0,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_ranked (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_cuenta TEXT NOT NULL,
                password_cuenta TEXT NOT NULL,
                nivel TEXT,
                precio REAL DEFAULT 0.0,
                estado TEXT DEFAULT 'No Usada',
                notas TEXT,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS correos_inbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                correo TEXT NOT NULL,
                password_correo TEXT NOT NULL,
                proveedor TEXT,
                notas TEXT,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_venta (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                password_cuenta TEXT DEFAULT '',
                rango TEXT NOT NULL,
                precio REAL NOT NULL,
                estado TEXT DEFAULT 'Por Vender',
                descripcion TEXT,
                fecha_publicacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS correos_gero (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                correo TEXT NOT NULL,
                password_correo TEXT NOT NULL,
                proveedor TEXT,
                notas TEXT,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_ranked_gero (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_cuenta TEXT NOT NULL,
                password_cuenta TEXT NOT NULL,
                nivel TEXT,
                precio REAL DEFAULT 0.0,
                estado TEXT DEFAULT 'No Usada',
                notas TEXT,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS correos_matias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                correo TEXT NOT NULL,
                password_correo TEXT NOT NULL,
                proveedor TEXT,
                notas TEXT,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_ranked_matias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_cuenta TEXT NOT NULL,
                password_cuenta TEXT NOT NULL,
                nivel TEXT,
                precio REAL DEFAULT 0.0,
                estado TEXT DEFAULT 'No Usada',
                notas TEXT,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS correos_inbox_comprados (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                correo TEXT NOT NULL,
                password_correo TEXT NOT NULL,
                proveedor TEXT,
                notas TEXT,
                es_problema INTEGER DEFAULT 0,
                fecha_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_ranked_ic (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_cuenta TEXT NOT NULL,
                password_cuenta TEXT NOT NULL,
                nivel TEXT,
                precio REAL DEFAULT 0.0,
                estado TEXT DEFAULT 'No Usada',
                notas TEXT,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_venta_milcao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                password_cuenta TEXT DEFAULT '',
                rango TEXT NOT NULL,
                precio REAL NOT NULL,
                estado TEXT DEFAULT 'Por Vender',
                descripcion TEXT,
                fecha_publicacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cuentas_venta_gero (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                password_cuenta TEXT DEFAULT '',
                rango TEXT NOT NULL,
                precio REAL NOT NULL,
                estado TEXT DEFAULT 'Por Vender',
                descripcion TEXT,
                fecha_publicacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS transferencias_ganancias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_destino TEXT NOT NULL,
                monto REAL NOT NULL,
                origen TEXT NOT NULL,
                usuario_origen TEXT,
                detalle TEXT,
                fecha_transferencia TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS retiros_ganancias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                monto_total REAL NOT NULL,
                descuento_boosteos REAL DEFAULT 0.0,
                descuento_cuentas REAL DEFAULT 0.0,
                fuentes TEXT NOT NULL,
                fecha_retiro TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS secciones_custom (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                descripcion TEXT,
                color TEXT DEFAULT 'primary',
                orden INTEGER DEFAULT 0,
                visible_milcao INTEGER DEFAULT 0,
                visible_gero INTEGER DEFAULT 0,
                creado_por TEXT,
                fecha_creacion TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS secciones_custom_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seccion_id INTEGER NOT NULL,
                titulo TEXT NOT NULL,
                url_destino TEXT NOT NULL,
                icono TEXT DEFAULT 'fas fa-link',
                FOREIGN KEY (seccion_id) REFERENCES secciones_custom(id) ON DELETE CASCADE
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eldorado_sync_state (
                entity TEXT PRIMARY KEY,
                last_sync_at TEXT,
                last_status TEXT,
                last_error TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eldorado_orders (
                eldorado_order_id TEXT PRIMARY KEY,
                buyer_name TEXT,
                game_name TEXT,
                offer_title TEXT,
                status TEXT,
                total_amount REAL,
                raw_json TEXT,
                local_boost_id INTEGER,
                updated_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eldorado_sales_matched (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                eldorado_order_id TEXT NOT NULL,
                account_email TEXT NOT NULL,
                tabla_origen TEXT NOT NULL,
                registro_id INTEGER NOT NULL,
                matched_at TEXT NOT NULL,
                UNIQUE(eldorado_order_id, account_email)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eldorado_offers (
                eldorado_offer_id TEXT PRIMARY KEY,
                title TEXT,
                price REAL,
                stock INTEGER,
                status TEXT,
                raw_json TEXT,
                updated_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eldorado_boosting_requests (
                request_id TEXT PRIMARY KEY,
                game_name TEXT,
                category_name TEXT,
                title TEXT,
                status TEXT,
                budget REAL DEFAULT 0.0,
                raw_json TEXT,
                updated_at TEXT
            )
        ''')

        cursor.execute("PRAGMA table_info(cuentas_ranked)")
        columnas = [col['name'] for col in cursor.fetchall()]
        if 'precio' not in columnas:
            cursor.execute("ALTER TABLE cuentas_ranked ADD COLUMN precio REAL DEFAULT 0.0")

        cursor.execute("PRAGMA table_info(correos_inbox_comprados)")
        cols_ic = [col['name'] for col in cursor.fetchall()]
        if 'es_problema' not in cols_ic:
            cursor.execute("ALTER TABLE correos_inbox_comprados ADD COLUMN es_problema INTEGER DEFAULT 0")

        for tabla_venta in ('cuentas_venta', 'cuentas_venta_milcao', 'cuentas_venta_gero'):
            cursor.execute(f"PRAGMA table_info({tabla_venta})")
            cols_v = [col['name'] for col in cursor.fetchall()]
            if 'password_cuenta' not in cols_v:
                cursor.execute(f"ALTER TABLE {tabla_venta} ADD COLUMN password_cuenta TEXT DEFAULT ''")

        cursor.execute("UPDATE cuentas_venta SET estado = 'Por Vender' WHERE estado = 'En Venta'")
        cursor.execute("UPDATE cuentas_venta_milcao SET estado = 'Por Vender' WHERE estado = 'En Venta'")
        cursor.execute("UPDATE cuentas_venta_gero SET estado = 'Por Vender' WHERE estado = 'En Venta'")

        usuarios_lista = [
            {'u': 'krefard', 'p': 'krefard123', 'n': 'Administrador Krefard', 'a': 1},
            {'u': 'xhariz', 'p': 'xhariz123', 'n': 'Xhariz', 'a': 0},
            {'u': 'nico', 'p': 'nico123', 'n': 'nico', 'a': 0},
            {'u': 'milcao', 'p': 'milcao123', 'n': 'milcao', 'a': 0},
            {'u': 'pache', 'p': 'pache123', 'n': 'pache', 'a': 0},
            {'u': 'gero', 'p': 'gero123', 'n': 'gero', 'a': 0},
            {'u': 'matias', 'p': 'matias123', 'n': 'matias', 'a': 0},
        ]

        for user in usuarios_lista:
            cursor.execute("SELECT COUNT(*) FROM usuarios WHERE nombre_usuario = ?", (user['u'],))
            if cursor.fetchone()[0] == 0:
                h = hashlib.sha256(user['p'].encode()).hexdigest()
                cursor.execute(
                    "INSERT INTO usuarios (nombre_usuario, password_hash, nombre_completo, es_admin) VALUES (?, ?, ?, ?)",
                    (user['u'], h, user['n'], user['a'])
                )

        cursor.execute("SELECT COUNT(*) FROM usuarios WHERE nombre_usuario = 'admin'")
        if cursor.fetchone()[0] > 0:
            cursor.execute("SELECT COUNT(*) FROM usuarios WHERE nombre_usuario = 'krefard'")
            if cursor.fetchone()[0] == 0:
                cursor.execute(
                    "UPDATE usuarios SET nombre_usuario = 'krefard', password_hash = ? WHERE nombre_usuario = 'admin'",
                    (hashlib.sha256('krefard123'.encode()).hexdigest(),)
                )

        conexion.commit()
    except Exception as e:
        print(f"Error al inicializar DB: {e}")
    finally:
        cursor.close()
        conexion.close()

inicializar_base_datos()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)