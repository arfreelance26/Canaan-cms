from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request, Response
from sqlalchemy.orm import Session
import models, schemas
from database import get_db
import auth
from media import set_blob, serve_media

router = APIRouter()

MAX_VIDEO_SIZE = 40 * 1024 * 1024

@router.get("/", response_model=schemas.HeroVideo)
def get_hero_video(db: Session = Depends(get_db)):
    db_video = db.query(models.HeroVideo).first()
    if not db_video:
        db_video = models.HeroVideo()
        db.add(db_video)
        db.commit()
        db.refresh(db_video)
    return db_video

@router.post("/content")
async def upload_hero_video(file: UploadFile = File(...), db: Session = Depends(get_db), current_user: models.AdminUser = Depends(auth.get_current_user)):
    if file.content_type != "video/mp4":
        raise HTTPException(status_code=400, detail="Invalid file type. Only MP4 videos allowed.")

    contents = await file.read()
    if len(contents) > MAX_VIDEO_SIZE:
        raise HTTPException(status_code=400, detail="File too large. Maximum 40MB.")

    db_video = db.query(models.HeroVideo).first()
    if not db_video:
        db_video = models.HeroVideo()
        db.add(db_video)

    set_blob(db_video, "video", contents)
    db.commit()
    return {"ok": True}

@router.get("/content")
def get_hero_video_content(request: Request, db: Session = Depends(get_db)):
    # Streams from the disk cache with native Range support instead of loading
    # the whole video into memory for every range request.
    return serve_media(request, db, models.HeroVideo, "video", "video/mp4", not_found="Video not found")
