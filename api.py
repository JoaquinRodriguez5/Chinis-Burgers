import os
import urllib.parse
import urllib.request
from typing import List, Optional
from datetime import datetime, time, date, timedelta
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import func
from pydantic import BaseModel

from database import (
    get_db, init_db, 
    InsumoModel, ProductoModel, RecetaModel, 
    VentaModel, VentaDetalleModel, GastoModel, AjusteCajaModel, TurnoModel
)

# Definir la zona horaria de Argentina
ARG_TZ = ZoneInfo("America/Argentina/Buenos_Aires")

USUARIOS_TURNOS = {
    "admin": os.getenv("TURNO_PASS_ADMIN", "1234"),
}

def validar_credenciales(usuario: str, password: str):
    u = usuario.strip().lower()
    if u not in USUARIOS_TURNOS or USUARIOS_TURNOS[u] != password:
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")
    return u

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

def enviar_notificacion_telegram(mensaje: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram no configurado en variables de entorno")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": mensaje,
            "parse_mode": "Markdown"
        }).encode("utf-8")
        
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        print("Error enviando alerta a Telegram:", e)

app = FastAPI(title="Chinis Burgers API")

init_db()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# ESQUEMAS PYDANTIC
# ==========================================
class ItemVentaSchema(BaseModel):
    producto_id: int
    cantidad: int
    notas: Optional[str] = ""

class VentaCreateSchema(BaseModel):
    items: List[ItemVentaSchema]
    metodo_pago: Optional[str] = "Efectivo"
    fecha_custom: Optional[str] = None
    total_override: Optional[float] = None
    pago_efectivo: Optional[float] = None
    pago_mp: Optional[float] = None

class InsumoCreate(BaseModel):
    nombre: str
    unidad_medida: str
    cantidad_comprada: float
    precio_total: float
    stock_minimo: float = 0.0

class InsumoUpdate(BaseModel):
    cantidad_stock: float
    costo_unitario: float

class RecetaItem(BaseModel):
    insumo_id: int
    cantidad_utilizada: float

class ProductoConRecetaCreate(BaseModel):
    nombre: str
    categoria: str
    precio_venta: float
    receta: List[RecetaItem]

class GastoCreate(BaseModel):
    concepto: str
    monto: float
    tipo: str
    metodo_pago: Optional[str] = "Efectivo"
    fecha_custom: Optional[str] = None

class TurnoAbrirSchema(BaseModel):
    usuario: str
    password: str
    caja_inicial: float = 0.0

class TurnoCerrarSchema(BaseModel):
    usuario: str
    password: str
    notas_cierre: Optional[str] = ""

# ==========================================
# ENDPOINTS - INSUMOS (INVENTARIO)
# ==========================================

@app.get("/insumos")
def listar_insumos(db: Session = Depends(get_db)):
    return db.query(InsumoModel).order_by(InsumoModel.nombre).all()

@app.post("/insumos")
def crear_o_actualizar_insumo(insumo: InsumoCreate, db: Session = Depends(get_db)):
    if insumo.cantidad_comprada <= 0:
        raise HTTPException(status_code=400, detail="La cantidad comprada debe ser mayor a 0")
    
    cantidad_real = insumo.cantidad_comprada

    if (insumo.unidad_medida == 'kg' or insumo.unidad_medida == 'l') and cantidad_real >= 100:
        cantidad_real = cantidad_real / 1000.0

    costo_unitario = insumo.precio_total / cantidad_real

    existente = db.query(InsumoModel).filter(InsumoModel.nombre == insumo.nombre).first()
    if existente:
        existente.cantidad_stock += cantidad_real
        existente.costo_unitario = costo_unitario
        db.commit()
        db.refresh(existente)
        return existente

    nuevo = InsumoModel(
        nombre=insumo.nombre,
        unidad_medida=insumo.unidad_medida,
        cantidad_stock=cantidad_real,
        costo_unitario=costo_unitario,
        stock_minimo=insumo.stock_minimo
    )
    db.add(nuevo)
    db.commit()
    db.refresh(nuevo)
    return nuevo

@app.put("/insumos/{insumo_id}")
def actualizar_insumo(insumo_id: int, datos: InsumoUpdate, db: Session = Depends(get_db)):
    insumo = db.query(InsumoModel).filter(InsumoModel.id == insumo_id).first()
    if not insumo:
        raise HTTPException(status_code=404, detail="Insumo no encontrado")
    
    insumo.cantidad_stock = float(datos.cantidad_stock)
    insumo.costo_unitario = float(datos.costo_unitario)
    db.add(insumo)
    db.commit()
    db.refresh(insumo)
    return insumo

@app.delete("/insumos/{insumo_id}")
def eliminar_insumo(insumo_id: int, db: Session = Depends(get_db)):
    insumo = db.query(InsumoModel).filter(InsumoModel.id == insumo_id).first()
    if not insumo:
        raise HTTPException(status_code=404, detail="Insumo no encontrado")
    
    db.delete(insumo)
    db.commit()
    return {"status": "ok", "message": f"Insumo '{insumo.nombre}' eliminado"}


# ==========================================
# ENDPOINTS - PRODUCTOS Y RECETAS
# ==========================================

@app.get("/productos")
def listar_productos(db: Session = Depends(get_db)):
    productos = db.query(ProductoModel).order_by(ProductoModel.nombre).all()
    resultado = []
    for p in productos:
        receta_items = db.query(RecetaModel, InsumoModel)\
            .join(InsumoModel, RecetaModel.insumo_id == InsumoModel.id)\
            .filter(RecetaModel.producto_id == p.id).all()
        ingredientes = [ins.nombre for _, ins in receta_items]
        
        costo_receta = 0.0
        receta_lista = []
        for r, ins in receta_items:
            costo_ingrediente = r.cantidad_utilizada * ins.costo_unitario
            costo_receta += costo_ingrediente
            receta_lista.append({
                "insumo_id": r.insumo_id,
                "insumo_nombre": ins.nombre,
                "unidad_medida": ins.unidad_medida,
                "cantidad_utilizada": r.cantidad_utilizada,
                "costo_unitario_insumo": ins.costo_unitario,
                "costo_total_ingrediente": costo_ingrediente,
                "ingredientes": ingredientes
            })

        ganancia_bruta = p.precio_venta - costo_receta
        margen_porcentaje = (ganancia_bruta / p.precio_venta * 100) if p.precio_venta > 0 else 0.0

        resultado.append({
            "id": p.id,
            "nombre": p.nombre,
            "categoria": getattr(p, 'categoria', 'Otros') or 'Otros',
            "precio_venta": p.precio_venta,
            "costo_produccion": costo_receta,
            "ganancia_bruta": ganancia_bruta,
            "margen_porcentaje": margen_porcentaje,
            "receta": receta_lista
        })
    return resultado

@app.post("/productos/con-receta")
def crear_producto_con_receta(producto_data: ProductoConRecetaCreate, db: Session = Depends(get_db)):
    nuevo_producto = ProductoModel(
        nombre=producto_data.nombre,
        categoria=producto_data.categoria,
        precio_venta=producto_data.precio_venta
    )
    db.add(nuevo_producto)
    db.commit()
    db.refresh(nuevo_producto)

    for item in producto_data.receta:
        nueva_receta = RecetaModel(
            producto_id=nuevo_producto.id,
            insumo_id=item.insumo_id,
            cantidad_utilizada=item.cantidad_utilizada
        )
        db.add(nueva_receta)
    
    db.commit()
    return {"status": "ok", "producto_id": nuevo_producto.id}

@app.put("/productos/{producto_id}")
def actualizar_producto_con_receta(producto_id: int, producto_data: ProductoConRecetaCreate, db: Session = Depends(get_db)):
    producto = db.query(ProductoModel).filter(ProductoModel.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    producto.nombre = producto_data.nombre
    producto.categoria = producto_data.categoria
    producto.precio_venta = producto_data.precio_venta

    db.query(RecetaModel).filter(RecetaModel.producto_id == producto_id).delete()

    for item in producto_data.receta:
        nueva_receta = RecetaModel(
            producto_id=producto_id,
            insumo_id=item.insumo_id,
            cantidad_utilizada=item.cantidad_utilizada
        )
        db.add(nueva_receta)

    db.commit()
    return {"status": "ok", "message": f"Producto {producto_id} actualizado"}

@app.delete("/productos/{producto_id}")
def eliminar_producto(producto_id: int, db: Session = Depends(get_db)):
    producto = db.query(ProductoModel).filter(ProductoModel.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    db.query(RecetaModel).filter(RecetaModel.producto_id == producto_id).delete()
    db.delete(producto)
    db.commit()
    return {"status": "ok", "message": f"Producto {producto_id} eliminado"}


# ==========================================
# ENDPOINTS - GASTOS FIJOS Y VARIABLES
# ==========================================

@app.get("/gastos")
def listar_gastos(db: Session = Depends(get_db)):
    return db.query(GastoModel).order_by(GastoModel.fecha.desc()).all()

@app.post("/gastos")
def crear_gasto(gasto_data: GastoCreate, db: Session = Depends(get_db)):
    fecha_gasto = datetime.now(ARG_TZ)
    if gasto_data.fecha_custom:
        try:
            fecha_gasto = datetime.fromisoformat(gasto_data.fecha_custom)
        except Exception:
            pass

    nuevo_gasto = GastoModel(
        concepto=gasto_data.concepto,
        monto=gasto_data.monto,
        tipo=gasto_data.tipo,
        metodo_pago=gasto_data.metodo_pago or "Efectivo",
        fecha=fecha_gasto
    )
    turno_activo = db.query(TurnoModel).filter(TurnoModel.estado == "ABIERTO").order_by(TurnoModel.id.desc()).first()
    nuevo_gasto.turno_id = turno_activo.id if turno_activo else None
    db.add(nuevo_gasto)
    db.commit()
    db.refresh(nuevo_gasto)
    return nuevo_gasto

@app.delete("/gastos/{gasto_id}")
def eliminar_gasto(gasto_id: int, db: Session = Depends(get_db)):
    gasto = db.query(GastoModel).filter(GastoModel.id == gasto_id).first()
    if not gasto:
        raise HTTPException(status_code=404, detail="Gasto no encontrado")
    db.delete(gasto)
    db.commit()
    return {"status": "ok", "message": f"Gasto {gasto_id} eliminado"}


# ==========================================
# ENDPOINTS - VENTAS Y METODOS DE PAGO
# ==========================================

@app.post("/ventas")
def registrar_venta(venta_data: VentaCreateSchema, db: Session = Depends(get_db)):
    try:
        # Determinar la fecha de la venta (si viene fecha_custom la usa; si no, hora actual de Argentina)
        fecha_venta = datetime.now(ARG_TZ)
        if hasattr(venta_data, 'fecha_custom') and venta_data.fecha_custom:
            try:
                fecha_venta = datetime.fromisoformat(venta_data.fecha_custom)
            except Exception:
                pass

        nueva_venta = VentaModel()
        nueva_venta.fecha = fecha_venta
        nueva_venta.total = 0.0
        nueva_venta.metodo_pago = getattr(venta_data, 'metodo_pago', 'Efectivo') or 'Efectivo'
        
        turno_activo = db.query(TurnoModel).filter(TurnoModel.estado == "ABIERTO").order_by(TurnoModel.id.desc()).first()
        nueva_venta.turno_id = turno_activo.id if turno_activo else None
        db.add(nueva_venta)
        db.flush()  # Asigna ID a nueva_venta

        total_venta = 0.0

        for item in venta_data.items:
            producto = db.query(ProductoModel).filter(ProductoModel.id == item.producto_id).first()
            if not producto:
                raise HTTPException(status_code=404, detail=f"Producto ID {item.producto_id} no encontrado")

            subtotal = producto.precio_venta * item.cantidad
            total_venta += subtotal

            receta_items = db.query(RecetaModel).filter(RecetaModel.producto_id == producto.id).all()
            for rec in receta_items:
                insumo = db.query(InsumoModel).filter(InsumoModel.id == rec.insumo_id).first()
                if insumo:
                    descuento = rec.cantidad_utilizada * item.cantidad
                    insumo.cantidad_stock -= descuento

            detalle = VentaDetalleModel(
                venta_id=nueva_venta.id,
                producto_id=producto.id,
                cantidad=item.cantidad,
                precio_unitario=producto.precio_venta,
                subtotal=subtotal,
                notas=(item.notas or "").strip()
            )
            db.add(detalle)

        total_final = float(venta_data.total_override) if (venta_data.total_override is not None and venta_data.total_override >= 0) else total_venta
        nueva_venta.total = total_final
        db.commit()
        db.refresh(nueva_venta)

        nueva_venta.total = total_final
        if nueva_venta.metodo_pago == "Mixto":
            ef = float(venta_data.pago_efectivo or 0.0)
            mp = float(venta_data.pago_mp or 0.0)
            if abs((ef + mp) - total_final) > 0.01:
                raise HTTPException(status_code=400, detail="La suma de Efectivo + MP debe coincidir con el total")
            nueva_venta.pago_efectivo = ef
            nueva_venta.pago_mp = mp
        elif nueva_venta.metodo_pago == "Efectivo":
            nueva_venta.pago_efectivo = total_final
            nueva_venta.pago_mp = 0.0
        elif nueva_venta.metodo_pago in ["Mercado Pago", "Transferencia"]:
            nueva_venta.pago_efectivo = 0.0
            nueva_venta.pago_mp = total_final
        else:
            nueva_venta.pago_efectivo = 0.0
            nueva_venta.pago_mp = 0.0

        # --- NOTIFICACIÓN DE COMANDA VIRTUAL A TELEGRAM ---
        try:
            msg_telegram = f"🍔 *¡NUEVA VENTA REGISTRADA!*\n"
            msg_telegram += f"🧾 *Ticket #:* {nueva_venta.id}\n"
            if nueva_venta.metodo_pago == "Mixto":
                msg_telegram += f"💳 *Pago:* Mixto (Ef: ${nueva_venta.pago_efectivo:.0f} | MP: ${nueva_venta.pago_mp:.0f})\n"
            else:
                msg_telegram += f"💳 *Pago:* {nueva_venta.metodo_pago}\n"
            msg_telegram += f"----------------------------\n"

            for item in venta_data.items:
                prod = db.query(ProductoModel).filter(ProductoModel.id == item.producto_id).first()
                if prod:
                    msg_telegram += f"• *{item.cantidad}x* {prod.nombre}\n"
                    if item.notas and item.notas.strip():
                        msg_telegram += f"   _↳ {item.notas.strip()}_\n"
                
            msg_telegram += f"----------------------------\n"
            msg_telegram += f"💰 *TOTAL:* ${total_final:.2f}"

            enviar_notificacion_telegram(msg_telegram)
        except Exception as err_tg:
            print("Error secundario al enviar Telegram:", err_tg)

        return {"mensaje": "Venta registrada con éxito", "id": nueva_venta.id, "total": nueva_venta.total}

    except Exception as e:
        db.rollback()
        print("ERROR EN REGISTRAR VENTA:", str(e))
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/ventas/dia/{fecha_str}")
def obtener_ventas_por_fecha(fecha_str: str, db: Session = Depends(get_db)):
    try:
        fecha_target = datetime.strptime(fecha_str, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Formato de fecha inválido. Usar YYYY-MM-DD")

    inicio_dia = datetime.combine(fecha_target, time.min)
    fin_dia = datetime.combine(fecha_target, time.max)

    ventas = db.query(VentaModel).filter(VentaModel.fecha >= inicio_dia, VentaModel.fecha <= fin_dia).order_by(VentaModel.fecha.desc()).all()
    
    resultado = []
    total_dia = 0.0

    for v in ventas:
        detalles = db.query(VentaDetalleModel, ProductoModel)\
            .join(ProductoModel, VentaDetalleModel.producto_id == ProductoModel.id)\
            .filter(VentaDetalleModel.venta_id == v.id).all()

        items_list = []
        for d, p in detalles:
            items_list.append({
                "producto_nombre": p.nombre,
                "cantidad": d.cantidad,
                "precio_unitario": d.precio_unitario,
                "subtotal": d.cantidad * d.precio_unitario,
                "notas": d.notas or ""
            })

        # Restar 3 horas para ajustar la hora almacenada en UTC a la hora de Argentina
        fecha_arg = v.fecha - timedelta(hours=3) if v.fecha else datetime.now()

        total_dia += v.total
        resultado.append({
            "id": v.id,
            "fecha_hora": fecha_arg.strftime("%H:%M"),
            "total": v.total,
            "metodo_pago": v.metodo_pago or "Efectivo",
            "items": items_list
        })

    return {
        "fecha": fecha_str,
        "total_dia": total_dia,
        "cantidad_ventas": len(ventas),
        "ventas": resultado
    }

@app.delete("/ventas/{venta_id}")
def eliminar_venta(venta_id: int, devolver_stock: bool = True, db: Session = Depends(get_db)):
    venta = db.query(VentaModel).filter(VentaModel.id == venta_id).first()
    if not venta:
        raise HTTPException(status_code=404, detail="Venta no encontrada")

    if devolver_stock:
        detalles = db.query(VentaDetalleModel).filter(VentaDetalleModel.venta_id == venta_id).all()
        for d in detalles:
            recetas = db.query(RecetaModel).filter(RecetaModel.producto_id == d.producto_id).all()
            for r in recetas:
                insumo = db.query(InsumoModel).filter(InsumoModel.id == r.insumo_id).first()
                if insumo:
                    insumo.cantidad_stock += (r.cantidad_utilizada * d.cantidad)

    db.query(VentaDetalleModel).filter(VentaDetalleModel.venta_id == venta_id).delete()
    db.delete(venta)
    db.commit()
    return {"status": "ok", "message": f"Venta {venta_id} eliminada"}


# ==========================================
# ENDPOINTS - METRICAS, DASHBOARD Y BALANCE
# ==========================================

@app.get("/ventas/buscar")
def buscar_ventas_global(db: Session = Depends(get_db)):
    ventas = db.query(VentaModel).order_by(VentaModel.fecha.desc()).limit(50).all()
    resultado = []

    for v in ventas:
        detalles = db.query(VentaDetalleModel, ProductoModel)\
            .join(ProductoModel, VentaDetalleModel.producto_id == ProductoModel.id)\
            .filter(VentaDetalleModel.venta_id == v.id).all()

        items_list = []
        for d, p in detalles:
            items_list.append({
                "producto_nombre": p.nombre,
                "cantidad": d.cantidad,
                "precio_unitario": d.precio_unitario,
                "subtotal": d.cantidad * d.precio_unitario,
                "notas": d.notas or ""
            })

        fecha_arg = v.fecha - timedelta(hours=3) if v.fecha else datetime.now()
        fecha_fmt = fecha_arg.strftime("%d/%m/%Y %H:%M")

        resultado.append({
            "id": v.id,
            "fecha_completa": fecha_fmt,
            "total": v.total,
            "metodo_pago": v.metodo_pago or "Efectivo",
            "items": items_list
        })

    return resultado

@app.get("/stats/dashboard")
def obtener_dashboard_stats(db: Session = Depends(get_db)):
    hoy_arg = datetime.now(ARG_TZ).date()
    hoy_inicio = datetime.combine(hoy_arg, time.min)
    hoy_fin = datetime.combine(datetime.utcnow().date(), time.max)
    
    ventas_hoy = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin).scalar()
        
    cant_ventas_hoy = db.query(func.count(VentaModel.id))\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin).scalar()

    # Desglose por métodos de pago hoy
    efectivo_hoy = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin, VentaModel.metodo_pago == 'Efectivo').scalar()

    mp_hoy = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin, VentaModel.metodo_pago.in_(['Mercado Pago', 'Transferencia'])).scalar()

    tarjeta_hoy = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin, VentaModel.metodo_pago == 'Tarjeta').scalar()

    gastos_hoy = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
        .filter(GastoModel.fecha >= hoy_inicio, GastoModel.fecha <= hoy_fin).scalar()

    ventas_detalles_hoy = db.query(VentaDetalleModel)\
        .join(VentaModel, VentaDetalleModel.venta_id == VentaModel.id)\
        .filter(VentaModel.fecha >= hoy_inicio, VentaModel.fecha <= hoy_fin).all()

    costo_insumos_hoy = 0.0
    for vd in ventas_detalles_hoy:
        recetas = db.query(RecetaModel, InsumoModel)\
            .join(InsumoModel, RecetaModel.insumo_id == InsumoModel.id)\
            .filter(RecetaModel.producto_id == vd.producto_id).all()
        for r, ins in recetas:
            costo_insumos_hoy += (r.cantidad_utilizada * ins.costo_unitario) * vd.cantidad

    ganancia_neta_hoy = ventas_hoy - costo_insumos_hoy - gastos_hoy

    top_productos = db.query(
        ProductoModel.nombre,
        func.sum(VentaDetalleModel.cantidad).label("total_vendido")
    ).join(VentaDetalleModel, ProductoModel.id == VentaDetalleModel.producto_id)\
     .group_by(ProductoModel.nombre)\
     .order_by(func.sum(VentaDetalleModel.cantidad).desc())\
     .limit(5).all()

    top_categorias = db.query(
        ProductoModel.categoria,
        func.sum(VentaDetalleModel.cantidad).label("total_vendido")
    ).join(VentaDetalleModel, ProductoModel.id == VentaDetalleModel.producto_id)\
     .group_by(ProductoModel.categoria)\
     .order_by(func.sum(VentaDetalleModel.cantidad).desc()).all()

    return {
        "ventas_hoy_monto": ventas_hoy,
        "ventas_hoy_cantidad": cant_ventas_hoy,
        "efectivo_hoy": efectivo_hoy,
        "mp_hoy": mp_hoy,
        "tarjeta_hoy": tarjeta_hoy,
        "gastos_hoy_monto": gastos_hoy,
        "costo_insumos_hoy": costo_insumos_hoy,
        "ganancia_neta_hoy": ganancia_neta_hoy,
        "top_productos": [{"nombre": p[0], "cantidad": p[1]} for p in top_productos],
        "top_categorias": [{"categoria": c[0], "cantidad": c[1]} for c in top_categorias]
    }

class AjusteCajaSchema(BaseModel):
    metodo_pago: str  # "Efectivo" o "Mercado Pago"
    saldo_real: float

@app.get("/caja/saldos")
def obtener_saldos_caja(db: Session = Depends(get_db)):
    ventas_ef_simple = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
            .filter(VentaModel.metodo_pago == 'Efectivo').scalar()
    ventas_ef_mixto = db.query(func.coalesce(func.sum(VentaModel.pago_efectivo), 0.0))\
            .filter(VentaModel.metodo_pago == 'Mixto').scalar()
    ventas_ef = ventas_ef_simple + ventas_ef_mixto

    ventas_mp_simple = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.metodo_pago.in_(['Mercado Pago', 'Transferencia'])).scalar()
    ventas_mp_mixto = db.query(func.coalesce(func.sum(VentaModel.pago_mp), 0.0))\
        .filter(VentaModel.metodo_pago == 'Mixto').scalar()
    ventas_mp = ventas_mp_simple + ventas_mp_mixto

    ventas_tj = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
        .filter(VentaModel.metodo_pago == 'Tarjeta').scalar()

    gastos_ef = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
        .filter(GastoModel.metodo_pago == 'Efectivo').scalar()
    gastos_mp = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
        .filter(GastoModel.metodo_pago.in_(['Mercado Pago', 'Transferencia'])).scalar()
    gastos_tj = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
        .filter(GastoModel.metodo_pago == 'Tarjeta').scalar()

    aj_ef = db.query(AjusteCajaModel).filter(AjusteCajaModel.metodo_pago == 'Efectivo').first()
    aj_mp = db.query(AjusteCajaModel).filter(AjusteCajaModel.metodo_pago == 'Mercado Pago').first()
    aj_tj = db.query(AjusteCajaModel).filter(AjusteCajaModel.metodo_pago == 'Tarjeta').first()

    offset_ef = aj_ef.monto_ajuste if aj_ef else 0.0
    offset_mp = aj_mp.monto_ajuste if aj_mp else 0.0
    offset_tj = aj_tj.monto_ajuste if aj_tj else 0.0

    return {
        "efectivo_disponible": (ventas_ef - gastos_ef) + offset_ef,
        "transferencia_disponible": (ventas_mp - gastos_mp) + offset_mp,
        "tarjeta_disponible": (ventas_tj - gastos_tj) + offset_tj,
        "efectivo_ingresos": ventas_ef,
        "efectivo_gastos": gastos_ef,
        "transferencia_ingresos": ventas_mp,
        "transferencia_gastos": gastos_mp
    }

@app.post("/caja/ajustar")
def ajustar_saldo_caja(data: AjusteCajaSchema, db: Session = Depends(get_db)):
    if data.metodo_pago == "Efectivo":
        ventas = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
            .filter(VentaModel.metodo_pago == 'Efectivo').scalar()
        gastos = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
            .filter(GastoModel.metodo_pago == 'Efectivo').scalar()
    elif data.metodo_pago in ["Mercado Pago", "Transferencia"]:
        ventas = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
            .filter(VentaModel.metodo_pago.in_(['Mercado Pago', 'Transferencia'])).scalar()
        gastos = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
            .filter(GastoModel.metodo_pago.in_(['Mercado Pago', 'Transferencia'])).scalar()
    else:
        ventas = db.query(func.coalesce(func.sum(VentaModel.total), 0.0))\
            .filter(VentaModel.metodo_pago == data.metodo_pago).scalar()
        gastos = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0))\
            .filter(GastoModel.metodo_pago == data.metodo_pago).scalar()

    nuevo_ajuste = data.saldo_real - (ventas - gastos)
    clave_metodo = "Mercado Pago" if data.metodo_pago in ["Mercado Pago", "Transferencia"] else data.metodo_pago

    registro = db.query(AjusteCajaModel).filter(AjusteCajaModel.metodo_pago == clave_metodo).first()
    if registro:
        registro.monto_ajuste = nuevo_ajuste
    else:
        registro = AjusteCajaModel(metodo_pago=clave_metodo, monto_ajuste=nuevo_ajuste)
        db.add(registro)

    db.commit()
    return {"status": "ok", "metodo_pago": clave_metodo, "saldo_real": data.saldo_real}

# ==========================================
# ENDPOINTS - APERTURA Y CIERRE DE TURNOS
# ==========================================

@app.get("/turno/activo")
def obtener_turno_activo(db: Session = Depends(get_db)):
    turno = db.query(TurnoModel).filter(TurnoModel.estado == "ABIERTO").order_by(TurnoModel.id.desc()).first()
    if not turno:
        return {"activo": False, "turno": None}
    return {
        "activo": True,
        "turno": {
            "id": turno.id,
            "usuario": turno.usuario,
            "fecha_apertura": turno.fecha_apertura.strftime("%d/%m/%Y %H:%M") if turno.fecha_apertura else "",
            "caja_inicial": turno.caja_inicial,
            "estado": turno.estado
        }
    }

@app.post("/turno/abrir")
def abrir_turno(data: TurnoAbrirSchema, db: Session = Depends(get_db)):
    usuario_ok = validar_credenciales(data.usuario, data.password)
    existente = db.query(TurnoModel).filter(TurnoModel.estado == "ABIERTO").first()
    if existente:
        raise HTTPException(status_code=400, detail=f"Ya hay un turno abierto (#{existente.id}) por {existente.usuario}")

    nuevo = TurnoModel(
        usuario=usuario_ok,
        fecha_apertura=datetime.now(ARG_TZ).replace(tzinfo=None),
        estado="ABIERTO",
        caja_inicial=float(data.caja_inicial or 0.0)
    )
    db.add(nuevo)
    db.commit()
    db.refresh(nuevo)
    return {
        "status": "ok",
        "turno": {
            "id": nuevo.id,
            "usuario": nuevo.usuario,
            "fecha_apertura": nuevo.fecha_apertura.strftime("%d/%m/%Y %H:%M"),
            "caja_inicial": nuevo.caja_inicial,
            "estado": nuevo.estado
        }
    }

@app.post("/turno/cerrar")
def cerrar_turno(data: TurnoCerrarSchema, db: Session = Depends(get_db)):
    validar_credenciales(data.usuario, data.password)
    turno = db.query(TurnoModel).filter(TurnoModel.estado == "ABIERTO").order_by(TurnoModel.id.desc()).first()
    if not turno:
        raise HTTPException(status_code=400, detail="No hay ningún turno abierto para cerrar")

    turno.fecha_cierre = datetime.now(ARG_TZ).replace(tzinfo=None)
    turno.estado = "CERRADO"
    turno.notas_cierre = data.notas_cierre or ""
    db.commit()
    return {"status": "ok", "turno_id": turno.id, "fecha_cierre": turno.fecha_cierre.strftime("%d/%m/%Y %H:%M")}

@app.get("/turnos")
def listar_turnos(fecha: Optional[str] = None, db: Session = Depends(get_db)):
    query = db.query(TurnoModel)
    if fecha:
        try:
            f = datetime.strptime(fecha, "%Y-%m-%d").date()
            query = query.filter(
                TurnoModel.fecha_apertura >= datetime.combine(f, time.min),
                TurnoModel.fecha_apertura <= datetime.combine(f, time.max)
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="Formato de fecha inválido (YYYY-MM-DD)")

    turnos = query.order_by(TurnoModel.fecha_apertura.desc()).limit(60).all()
    resultado = []
    for t in turnos:
        total_ventas = db.query(func.coalesce(func.sum(VentaModel.total), 0.0)).filter(VentaModel.turno_id == t.id).scalar()
        total_gastos = db.query(func.coalesce(func.sum(GastoModel.monto), 0.0)).filter(GastoModel.turno_id == t.id).scalar()
        resultado.append({
            "id": t.id,
            "usuario": t.usuario,
            "estado": t.estado,
            "fecha_apertura": t.fecha_apertura.strftime("%d/%m/%Y %H:%M") if t.fecha_apertura else "-",
            "fecha_cierre": t.fecha_cierre.strftime("%d/%m/%Y %H:%M") if t.fecha_cierre else "En curso",
            "caja_inicial": t.caja_inicial,
            "total_ventas": float(total_ventas),
            "total_gastos": float(total_gastos)
        })
    return resultado

@app.get("/turnos/{turno_id}")
def detalle_turno(turno_id: int, db: Session = Depends(get_db)):
    t = db.query(TurnoModel).filter(TurnoModel.id == turno_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Turno no encontrado")

    ventas = db.query(VentaModel).filter(VentaModel.turno_id == t.id).order_by(VentaModel.fecha.desc()).all()
    gastos = db.query(GastoModel).filter(GastoModel.turno_id == t.id).order_by(GastoModel.fecha.desc()).all()

    total_ef = sum(v.total for v in ventas if v.metodo_pago == "Efectivo")
    total_mp = sum(v.total for v in ventas if v.metodo_pago in ["Mercado Pago", "Transferencia"])
    total_tj = sum(v.total for v in ventas if v.metodo_pago == "Tarjeta")

    ventas_lista = []
    resumen_productos = {}
    for v in ventas:
        detalles = db.query(VentaDetalleModel, ProductoModel)\
            .join(ProductoModel, VentaDetalleModel.producto_id == ProductoModel.id)\
            .filter(VentaDetalleModel.venta_id == v.id).all()
        items = []
        for d, p in detalles:
            items.append({"producto": p.nombre, "cantidad": d.cantidad, "subtotal": d.subtotal})
            resumen_productos[p.nombre] = resumen_productos.get(p.nombre, 0) + d.cantidad
        ventas_lista.append({
            "id": v.id,
            "hora": v.fecha.strftime("%H:%M") if v.fecha else "",
            "metodo_pago": v.metodo_pago or "Efectivo",
            "total": v.total,
            "items": items
        })

    gastos_lista = [{
        "concepto": g.concepto,
        "tipo": g.tipo,
        "metodo_pago": g.metodo_pago or "Efectivo",
        "monto": g.monto
    } for g in gastos]

    sueldos_pagados = [g for g in gastos_lista if "sueldo" in g["tipo"].lower() or "sueldo" in g["concepto"].lower()]

    return {
        "id": t.id,
        "usuario": t.usuario,
        "estado": t.estado,
        "fecha_apertura": t.fecha_apertura.strftime("%d/%m/%Y %H:%M") if t.fecha_apertura else "-",
        "fecha_cierre": t.fecha_cierre.strftime("%d/%m/%Y %H:%M") if t.fecha_cierre else "En curso",
        "caja_inicial": t.caja_inicial,
        "notas_cierre": t.notas_cierre or "",
        "total_ventas": float(total_ef + total_mp + total_tj),
        "total_efectivo": float(total_ef),
        "total_mp": float(total_mp),
        "total_tarjeta": float(total_tj),
        "total_gastos": float(sum(g["monto"] for g in gastos_lista)),
        "se_pago_empleados": len(sueldos_pagados) > 0,
        "monto_sueldos": float(sum(g["monto"] for g in sueldos_pagados)),
        "resumen_productos": [{"nombre": k, "cantidad": v} for k, v in sorted(resumen_productos.items(), key=lambda x: x[1], reverse=True)],
        "ventas": ventas_lista,
        "gastos": gastos_lista
    }

@app.get("/ping")
def ping():
    return {"status": "ok", "message": "Chinis Burgers API activa"}