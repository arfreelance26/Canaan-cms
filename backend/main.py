from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import text
from sqlalchemy.orm import Session
from datetime import timedelta
from database import engine, Base, get_db, SessionLocal
import models, schemas, auth
from routers import achievements, circulars, teams, cargos, services, licenses, branches, exchange_rates, fleets, owner_images, hero_video, contact
from limiter import limiter
from http_cache import ResponseCacheMiddleware, SelectiveGZipMiddleware, SecurityHeadersMiddleware
import media
import threading

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

import os
from dotenv import load_dotenv

load_dotenv()

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")
IS_PRODUCTION = os.getenv("ENVIRONMENT") == "production"

_MIGRATIONS = [
    "ALTER TABLE circulars ADD COLUMN circular_name TEXT",
    "ALTER TABLE circulars ADD COLUMN date TEXT",
    "ALTER TABLE team_members ADD COLUMN rank INTEGER DEFAULT 0",
    "ALTER TABLE branches ADD COLUMN map_link TEXT",
    "ALTER TABLE achievements ADD COLUMN image_blob BLOB",
    # Content hashes for cache validation / versioned media URLs
    "ALTER TABLE achievements ADD COLUMN image_etag TEXT",
    "ALTER TABLE circulars ADD COLUMN pdf_etag TEXT",
    "ALTER TABLE team_members ADD COLUMN image_etag TEXT",
    "ALTER TABLE cargo_images ADD COLUMN image_etag TEXT",
    "ALTER TABLE services ADD COLUMN image_etag TEXT",
    "ALTER TABLE licenses ADD COLUMN image_etag TEXT",
    "ALTER TABLE branches ADD COLUMN image_etag TEXT",
    "ALTER TABLE fleets ADD COLUMN image_etag TEXT",
    "ALTER TABLE owner_images ADD COLUMN image_etag TEXT",
    "ALTER TABLE hero_videos ADD COLUMN video_etag TEXT",
    # Indexes for the columns lists are sorted/filtered by
    "CREATE INDEX IF NOT EXISTS ix_team_members_rank ON team_members (rank)",
    "CREATE INDEX IF NOT EXISTS ix_cargo_images_category_id ON cargo_images (category_id)",
    "CREATE INDEX IF NOT EXISTS ix_contact_messages_is_read ON contact_messages (is_read)",
    "CREATE INDEX IF NOT EXISTS ix_contact_messages_created_at ON contact_messages (created_at)",
]

MEDIA_FIELDS = [
    (models.Achievement, "image"), (models.Circular, "pdf"), (models.TeamMember, "image"),
    (models.CargoImage, "image"), (models.Service, "image"), (models.License, "image"),
    (models.Branch, "image"), (models.Fleet, "image"), (models.OwnerImage, "image"),
    (models.HeroVideo, "video"),
]


def _backfill_media_hashes():
    db = SessionLocal()
    try:
        media.backfill_etags(db, MEDIA_FIELDS)
    except Exception as exc:  # never break startup over this; serve_media backfills lazily too
        print(f"Media hash backfill skipped: {exc}")
    finally:
        db.close()


def init_db():
    """Idempotent schema setup. Runs at import so it also happens under
    Phusion Passenger, which may skip the ASGI lifespan."""
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        for stmt in _MIGRATIONS:
            try:
                conn.execute(text(stmt))
                conn.commit()
            except Exception:
                conn.rollback()
    # Hash existing media in the background so startup stays fast.
    threading.Thread(target=_backfill_media_hashes, daemon=True).start()


init_db()

@asynccontextmanager
async def lifespan(app: FastAPI):
    db = SessionLocal()
    try:
        # .env is the sole source of truth for admin credentials — always keep
        # the stored admin in sync with it. No user-facing way to change credentials.
        if ADMIN_USERNAME and ADMIN_PASSWORD:
            admin = db.query(models.AdminUser).first()
            if not admin:
                db.add(models.AdminUser(username=ADMIN_USERNAME, hashed_password=auth.get_password_hash(ADMIN_PASSWORD)))
                db.commit()
            else:
                changed = False
                if admin.username != ADMIN_USERNAME:
                    admin.username = ADMIN_USERNAME
                    changed = True
                if not auth.verify_password(ADMIN_PASSWORD, admin.hashed_password):
                    admin.hashed_password = auth.get_password_hash(ADMIN_PASSWORD)
                    changed = True
                if changed:
                    db.commit()
    finally:
        db.close()

    yield


app = FastAPI(
    lifespan=lifespan,
    title="Canaan CMS Backend API",
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


ALLOWED_ORIGINS = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000,https://canaan-portfolio.vercel.app,https://canaan-cms.vercel.app",
).split(",")

# Added innermost-first: requests flow CORS -> security headers -> gzip -> response cache -> app.
app.add_middleware(ResponseCacheMiddleware)
app.add_middleware(SelectiveGZipMiddleware, minimum_size=500)
app.add_middleware(SecurityHeadersMiddleware, hsts=IS_PRODUCTION)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["ETag", "Content-Range", "Accept-Ranges"],
    max_age=86400,  # browsers cache the preflight for a day instead of sending OPTIONS before every CMS call
)


_admin_synced = False  # the .env -> DB admin sync only needs to run once per process


@app.post("/api/auth/login", response_model=schemas.Token, tags=["Auth"])
@limiter.limit("5/minute")
def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    # Fallback seed/sync for environments where lifespan is bypassed (e.g. Phusion Passenger).
    # .env is the sole source of truth — always keep the stored admin in sync with it.
    global _admin_synced
    if ADMIN_USERNAME and ADMIN_PASSWORD and not _admin_synced:
        try:
            admin_check = db.query(models.AdminUser).first()
            if not admin_check:
                db.add(models.AdminUser(username=ADMIN_USERNAME, hashed_password=auth.get_password_hash(ADMIN_PASSWORD)))
                db.commit()
            else:
                changed = False
                if admin_check.username != ADMIN_USERNAME:
                    admin_check.username = ADMIN_USERNAME
                    changed = True
                if not auth.verify_password(ADMIN_PASSWORD, admin_check.hashed_password):
                    admin_check.hashed_password = auth.get_password_hash(ADMIN_PASSWORD)
                    changed = True
                if changed:
                    db.commit()
            _admin_synced = True
        except Exception:
            pass

    user = db.query(models.AdminUser).filter(models.AdminUser.username == form_data.username).first()
    if not user or not auth.verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = auth.create_access_token(
        data={"sub": user.username}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}


@app.get("/api/auth/me", tags=["Auth"])
def get_current_admin(current_user: models.AdminUser = Depends(auth.get_current_user)):
    return {"username": current_user.username}


app.include_router(achievements.router, prefix="/api/achievements", tags=["Achievements"])
app.include_router(circulars.router, prefix="/api/circulars", tags=["Circulars"])
app.include_router(teams.router, prefix="/api/teams", tags=["Teams"])
app.include_router(cargos.router, prefix="/api/cargos", tags=["Cargos"])
app.include_router(services.router, prefix="/api/services", tags=["Services"])
app.include_router(licenses.router, prefix="/api/licenses", tags=["Licenses"])
app.include_router(branches.router, prefix="/api/branches", tags=["Branches"])
app.include_router(exchange_rates.router, prefix="/api/exchange-rates", tags=["Exchange Rates"])
app.include_router(fleets.router, prefix="/api/fleets", tags=["Fleets"])
app.include_router(owner_images.router, prefix="/api/owner-image", tags=["Owner Image"])
app.include_router(hero_video.router, prefix="/api/hero-video", tags=["Hero Video"])
app.include_router(contact.router, prefix="/api/contact", tags=["Contact"])

@app.get("/")
def read_root():
    return {"message": "Welcome to the CMS API"}
