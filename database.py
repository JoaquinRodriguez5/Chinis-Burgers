import os
from datetime import datetime
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, ForeignKey, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, relationship
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://user:password@localhost/dbname")

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def hora_argentina():
    return datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
# --- MODELOS DE LA BASE DE DATOS ---

class InsumoModel(Base):
    __tablename__ = "insumos"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String, nullable=False)
    unidad_medida = Column(String, nullable=False)
    cantidad_stock = Column(Float, default=0.0)
    costo_unitario = Column(Float, default=0.0)
    stock_minimo = Column(Float, default=0.0)

class ProductoModel(Base):
    __tablename__ = "productos"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String, nullable=False)
    categoria = Column(String, default="Otros")
    precio_venta = Column(Float, nullable=False)

    recetas = relationship("RecetaModel", back_populates="producto", cascade="all, delete-orphan")

class RecetaModel(Base):
    __tablename__ = "recetas"

    id = Column(Integer, primary_key=True, index=True)
    producto_id = Column(Integer, ForeignKey("productos.id", ondelete="CASCADE"), nullable=False)
    insumo_id = Column(Integer, ForeignKey("insumos.id", ondelete="CASCADE"), nullable=False)
    cantidad_utilizada = Column(Float, nullable=False)

    producto = relationship("ProductoModel", back_populates="recetas")
    insumo = relationship("InsumoModel")

class VentaModel(Base):
    __tablename__ = "ventas"

    id = Column(Integer, primary_key=True, index=True)
    fecha = Column(DateTime, default=hora_argentina)
    total = Column(Float, default=0.0)
    metodo_pago = Column(String, default="Efectivo")
    turno_id = Column(Integer, ForeignKey("turnos.id"), nullable=True)
    pago_efectivo = Column(Float, default=0.0)
    pago_mp = Column(Float, default=0.0)

    detalles = relationship("VentaDetalleModel", back_populates="venta", cascade="all, delete-orphan")

class VentaDetalleModel(Base):
    __tablename__ = "detalle_ventas"

    id = Column(Integer, primary_key=True, index=True)
    venta_id = Column(Integer, ForeignKey("ventas.id", ondelete="CASCADE"), nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    cantidad = Column(Integer, nullable=False)
    precio_unitario = Column(Float, nullable=False)
    subtotal = Column(Float, nullable=False)
    notas = Column(String, default="")

    venta = relationship("VentaModel", back_populates="detalles")
    producto = relationship("ProductoModel")

class GastoModel(Base):
    __tablename__ = "gastos"

    id = Column(Integer, primary_key=True, index=True)
    concepto = Column(String, nullable=False)
    monto = Column(Float, nullable=False)
    tipo = Column(String, default="General")
    metodo_pago = Column(String, default="Efectivo")
    fecha = Column(DateTime, default=hora_argentina)
    turno_id = Column(Integer, ForeignKey("turnos.id"), nullable=True)

class AjusteCajaModel(Base):
    __tablename__ = "ajustes_caja"

    id = Column(Integer, primary_key=True, index=True)
    metodo_pago = Column(String, unique=True, nullable=False)
    monto_ajuste = Column(Float, default=0.0)

class TurnoModel(Base):
    __tablename__ = "turnos"

    id = Column(Integer, primary_key=True, index=True)
    usuario = Column(String, nullable=False)
    fecha_apertura = Column(DateTime, default=hora_argentina)
    fecha_cierre = Column(DateTime, nullable=True)
    estado = Column(String, default="ABIERTO")  # "ABIERTO" o "CERRADO"
    caja_inicial = Column(Float, default=0.0)
    notas_cierre = Column(String, nullable=True)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db():
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        try:
            conn.execute(text("ALTER TABLE ventas ADD COLUMN IF NOT EXISTS metodo_pago VARCHAR DEFAULT 'Efectivo';"))
            conn.execute(text("ALTER TABLE productos ADD COLUMN IF NOT EXISTS categoria VARCHAR DEFAULT 'Otros';"))
            conn.execute(text("ALTER TABLE insumos ADD COLUMN IF NOT EXISTS stock_minimo FLOAT DEFAULT 0.0;"))
            conn.execute(text("ALTER TABLE gastos ADD COLUMN IF NOT EXISTS metodo_pago VARCHAR DEFAULT 'Efectivo';"))
            conn.execute(text("ALTER TABLE ventas ADD COLUMN IF NOT EXISTS turno_id INTEGER;"))
            conn.execute(text("ALTER TABLE gastos ADD COLUMN IF NOT EXISTS turno_id INTEGER;"))
            conn.execute(text("ALTER TABLE ventas ADD COLUMN IF NOT EXISTS pago_efectivo FLOAT DEFAULT 0.0;"))
            conn.execute(text("ALTER TABLE ventas ADD COLUMN IF NOT EXISTS pago_mp FLOAT DEFAULT 0.0;"))
            conn.execute(text("ALTER TABLE detalle_ventas ADD COLUMN IF NOT EXISTS notas VARCHAR DEFAULT '';"))
            conn.commit()
        except Exception as e:
            print("Verificación de columnas SQL:", e)