from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.access import upsert_user
from app.core.audit import audit_log
from app.core.database import get_db
from app.core.security import UserContext, get_current_user

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/verify")
def verify(current_user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    user = upsert_user(db, current_user)
    db.commit()
    audit_log("auth.verify", auth0_sub=current_user.sub, user_id=user["id"])
    return {"status": "ok", "user": user}
