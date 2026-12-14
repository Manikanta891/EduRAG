"""Pilot browser sessions and college-issued bearer credentials."""

import hashlib
import hmac
import json
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from src.api.dependencies import get_pipeline
from src.orchestration.contracts import StudentContext
from src.storage.pilot import SESSION_SECONDS, login, revoke_session, session_account

bearer = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/api/auth")
COOKIE = "edurag_session"


def require_csrf(request: Request):
    origin = request.headers.get("origin")
    allowed = {str(request.base_url).rstrip("/")}
    allowed.update(value.strip().rstrip("/") for value in os.getenv("EDURAG_DEV_ORIGINS", "").split(",") if value.strip())
    if (
        request.headers.get("x-edurag-csrf") != "1"
        or (origin is not None and origin not in allowed)
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "The mutation must come from the EduRAG app.")


def authenticate(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    pipeline=Depends(get_pipeline),
):
    if "authorization" not in request.headers:
        account = session_account(pipeline.db, request.cookies.get(COOKIE, ""))
        if account:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                require_csrf(request)
            return account
    if credentials is None or not 32 <= len(credentials.credentials) <= 256:
        raise HTTPException(401, "A college-issued bearer credential is required.", headers={"WWW-Authenticate": "Bearer"})
    digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    accounts = json.loads(os.environ.get("EDURAG_ACCESS_TOKENS", "{}"))
    for stored_digest, account in accounts.items():
        if hmac.compare_digest(stored_digest, digest):
            return account
    raise HTTPException(401, "Invalid college credential.", headers={"WWW-Authenticate": "Bearer"})


def require_admin(account=Depends(authenticate)):
    if account.get("role") != "admin" or not account.get("id"):
        raise HTTPException(403, "Administrator access is required.")
    return account["id"]


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


@router.post("/login", dependencies=[Depends(require_csrf)])
def login_endpoint(body: LoginInput, request: Request, response: Response, pipeline=Depends(get_pipeline)):
    address = request.client.host if request.client else "unknown"
    account, token, retry_after = login(pipeline.db, body.username.strip(), body.password, address)
    if retry_after:
        raise HTTPException(429, "Too many login attempts. Try again later.", headers={"Retry-After": str(retry_after)})
    if not account:
        raise HTTPException(401, "Incorrect username or password.")
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=request.url.scheme == "https", samesite="lax", path="/api")
    response.headers["Cache-Control"] = "no-store"
    return account


@router.get("/me")
def me(response: Response, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    response.headers["Cache-Control"] = "no-store"
    if "username" in account:
        return account
    if account.get("role") == "student":
        student = load_student(pipeline.db, account)
        return {"id": student.student_id, "username": student.student_id, "name": student.name, "role": "student",
                "department": student.department, "semester": student.semester, "section": student.section}
    return {"id": account["id"], "username": account["id"], "name": account.get("name", account["id"]),
            "role": account["role"]}


@router.post("/logout", status_code=204, dependencies=[Depends(require_csrf)])
def logout(request: Request, account=Depends(authenticate), pipeline=Depends(get_pipeline)):
    response = Response(status_code=204)
    revoke_session(pipeline.db, request.cookies.get(COOKIE, ""), account["id"])
    response.delete_cookie(COOKIE, path="/api", httponly=True, samesite="lax")
    return response


def load_student(db, account):
    if account.get("role") != "student" or not account.get("id"):
        raise HTTPException(403, "Student access is required.")
    row = db.get_student(account["id"])
    if not row:
        raise HTTPException(403, "An official student profile is required.")
    return StudentContext(
        student_id=row["student_id"], name=row["full_name"], department=row["department"],
        semester=row["current_semester"], section=row["section"],
        **({"college": "Sagi Rama Krishnam Raju Engineering College (Autonomous)"} if row["college_id"] == "B9" else {}),
    )
