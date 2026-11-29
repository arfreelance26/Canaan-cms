from sqlalchemy import Column, Integer, String, Text, LargeBinary, ForeignKey, Date, DateTime, Boolean
from sqlalchemy.orm import relationship, deferred
from datetime import datetime
from database import Base

class AdminUser(Base):
    __tablename__ = "admin_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True)
    hashed_password = Column(String)

class Achievement(Base):
    __tablename__ = "achievements"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(Text)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class Circular(Base):
    __tablename__ = "circulars"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(Text)
    circular_name = Column(String, nullable=True)
    date = Column(Date, nullable=True)
    pdf_blob = deferred(Column(LargeBinary))
    pdf_etag = Column(String, nullable=True)

class TeamMember(Base):
    __tablename__ = "team_members"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    designation = Column(String)
    email = Column(String, index=True)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)
    rank = Column(Integer, default=0, index=True)

class CargoCategory(Base):
    __tablename__ = "cargo_categories"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)

    images = relationship("CargoImage", back_populates="category", cascade="all, delete-orphan", order_by="CargoImage.id", lazy="selectin")

class CargoImage(Base):
    __tablename__ = "cargo_images"

    id = Column(Integer, primary_key=True, index=True)
    category_id = Column(Integer, ForeignKey("cargo_categories.id", ondelete="CASCADE"), index=True)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

    category = relationship("CargoCategory", back_populates="images")

class Service(Base):
    __tablename__ = "services"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(Text)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class License(Base):
    __tablename__ = "licenses"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(Text)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class Branch(Base):
    __tablename__ = "branches"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    address = Column(Text)
    map_link = Column(Text)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class CustomsExchangeRate(Base):
    __tablename__ = "customs_exchange_rates"

    id = Column(Integer, primary_key=True, index=True)
    usd = Column(String)
    aed = Column(String)
    gbp = Column(String)
    eur = Column(String)

class Fleet(Base):
    __tablename__ = "fleets"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, index=True)
    description = Column(Text)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class OwnerImage(Base):
    __tablename__ = "owner_images"

    id = Column(Integer, primary_key=True, index=True)
    image_blob = deferred(Column(LargeBinary))
    image_etag = Column(String, nullable=True)

class HeroVideo(Base):
    __tablename__ = "hero_videos"

    id = Column(Integer, primary_key=True, index=True)
    video_blob = deferred(Column(LargeBinary))
    video_etag = Column(String, nullable=True)

class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(Integer, primary_key=True, index=True)
    inquiry_type = Column(String, index=True)
    name = Column(String)
    email = Column(String, index=True)
    phone = Column(String, nullable=True)
    message = Column(Text, nullable=True)

    # Shipping
    company_name = Column(String, nullable=True)
    shipping_mode = Column(String, nullable=True)
    port_of_loading = Column(String, nullable=True)
    port_of_discharge = Column(String, nullable=True)
    container_type = Column(String, nullable=True)
    weight = Column(String, nullable=True)
    factory_location = Column(String, nullable=True)

    # Transportation
    transport_export_import = Column(String, nullable=True)
    pickup_location = Column(String, nullable=True)
    delivery_location = Column(String, nullable=True)
    transport_cargo_type = Column(String, nullable=True)

    # RFID Seals
    quantity = Column(String, nullable=True)
    rfid_org_name = Column(String, nullable=True)

    is_read = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
