from collections.abc import Generator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import uuid4

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.auth import EXAMPLES, PASSWORDS, PERMISSIONS, can_read, make_token, permissions, verify_password
from app.config import Settings
from app.models import AuditEvent, Department, PlatformState, Role, User, user_roles
from app.database import make_engine
from app.schemas import DepartmentInput, Login, PasswordChange, RoleInput, UserCreate, UserUpdate

bearer = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Generator[Session, None, None]:
    with request.app.state.sessions() as session:
        yield session


DB = Annotated[Session, Depends(get_db)]


def current_user(request: Request, db: DB,
                 credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    error = HTTPException(401, "登录已失效，请重新登录", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise error
    try:
        claims = jwt.decode(credentials.credentials, request.app.state.settings.jwt_secret.get_secret_value(),
                            algorithms=["HS256"], issuer="knowledge-hub", audience="hub-web",
                            options={"require": ["sub", "ver", "exp", "iat"]})
    except jwt.InvalidTokenError:
        raise error
    user = db.get(User, claims["sub"])
    if user is None or not user.enabled or claims["ver"] != user.token_version:
        raise error
    return user


Identity = Annotated[User, Depends(current_user)]


def organization_admin(user: Identity) -> User:
    if "admin.organization" not in permissions(user):
        raise HTTPException(403, "当前账号没有此操作权限")
    return user


Admin = Annotated[User, Depends(organization_admin)]


def user_data(user: User) -> dict:
    return {"id": user.id, "username": user.username, "display_name": user.display_name,
            "department_id": user.department_id, "enabled": user.enabled,
            "role_ids": [role.id for role in user.roles],
            "role_names": [role.name for role in user.roles], "permissions": sorted(permissions(user))}


def commit_change(db: Session, actor: User, event: str, object_id: str) -> None:
    # 变更、epoch 与审计同事务提交，不让缓存看到半次授权修改。
    db.execute(update(PlatformState).where(PlatformState.id == 1)
               .values(security_epoch=PlatformState.security_epoch + 1))
    db.add(AuditEvent(id=str(uuid4()), actor_id=actor.id, event_type=event, object_id=object_id))
    db.commit()


def selected_roles(db: Session, ids: list[str]) -> list[Role]:
    roles = list(db.scalars(select(Role).where(Role.id.in_(set(ids)))))
    if len(roles) != len(set(ids)):
        raise HTTPException(422, "角色不存在")
    return roles


def check_department(db: Session, department_id: str) -> None:
    if db.get(Department, department_id) is None:
        raise HTTPException(422, "部门不存在")


def validate_parent(db: Session, parent_id: str | None, item_id: str | None = None) -> None:
    visited = {item_id} if item_id else set()
    while parent_id:
        if parent_id in visited:
            raise HTTPException(422, "部门不能形成循环")
        visited.add(parent_id)
        department = db.get(Department, parent_id)
        if department is None:
            raise HTTPException(422, "上级部门不存在")
        parent_id = department.parent_id


def create_app(settings: Settings | None = None, sessions=None) -> FastAPI:
    settings = settings or Settings()
    engine = None
    if sessions is None:
        engine = make_engine(settings)
        sessions = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(app):
        yield
        sender = getattr(app.state, "task_sender", None)
        if sender is not None and hasattr(sender, "close"):
            sender.close()
        if engine is not None:
            engine.dispose()

    app = FastAPI(title="Knowledge Hub", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    from app.task_api import router as task_router
    from app.knowledge import router as knowledge_router
    from app.query_api import router as query_router
    from app.operations_model_config import router as model_config_router
    from app.operations_api import router as operations_router
    from app.retrieval_api import router as retrieval_router
    app.include_router(task_router)
    app.include_router(knowledge_router)
    app.include_router(query_router)
    app.include_router(model_config_router)
    app.include_router(operations_router)
    app.include_router(retrieval_router)

    from app.errors import AppError
    @app.exception_handler(AppError)
    async def service_error(request, exc):
        return JSONResponse({"message": exc.message, "code": exc.code}, status_code=exc.http_status)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({"message": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Pydantic 默认错误含 input；登录密码等请求值不可回显。
        return JSONResponse({"message": "请求字段不符合约定", "fields": [list(e["loc"]) for e in exc.errors()]}, status_code=422)

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({"message": "名称已存在或仍被引用，请刷新后检查"}, status_code=409)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return JSONResponse({"message": "数据服务暂时不可用"}, status_code=503)

    @app.get("/health")
    def health():
        return {"status": "ok", "version": "0.2.0"}

    @app.get("/ready")
    def ready(db: DB):
        state = db.get(PlatformState, 1)
        if state is None:
            raise HTTPException(503, "数据库尚未初始化")
        return {"status": "ready"}

    @app.post("/api/v1/auth/login")
    def login(payload: Login, request: Request, db: DB):
        user = db.scalar(select(User).where(User.username == payload.username))
        if not user or not user.enabled or not verify_password(payload.password, user.password_hash):
            raise HTTPException(401, "账号或密码不正确")
        db.add(AuditEvent(id=str(uuid4()), actor_id=user.id, event_type="auth.login"))
        db.commit()
        return {"access_token": make_token(user, settings.jwt_secret.get_secret_value(), settings.token_minutes),
                "token_type": "bearer", "user": user_data(user)}

    @app.get("/api/v1/auth/me")
    def me(user: Identity, db: DB):
        state = db.get(PlatformState, 1)
        return {**user_data(user), "security_epoch": state.security_epoch}

    @app.post("/api/v1/auth/logout")
    def logout(user: Identity, db: DB):
        user.token_version += 1
        commit_change(db, user, "auth.logout", user.id)
        return {"logged_out": True}

    @app.post("/api/v1/auth/password")
    def change_password(payload: PasswordChange, user: Identity, db: DB):
        token_version = user.token_version
        current = db.get(User, user.id, populate_existing=True, with_for_update=True)
        if current is None or not current.enabled or current.token_version != token_version:
            raise HTTPException(401, "登录已失效，请重新登录", headers={"WWW-Authenticate": "Bearer"})
        if not verify_password(payload.current_password, current.password_hash):
            raise HTTPException(400, "当前密码不正确")
        current.password_hash = PASSWORDS.hash(payload.new_password)
        current.token_version += 1
        commit_change(db, current, "auth.password_changed", current.id)
        return {"password_changed": True}

    @app.get("/api/v1/access/examples")
    def examples(user: Identity):
        return {"synthetic": True, "items": [{"id": key, "label": label, "allowed": can_read(user, scope)}
                                               for key, (label, scope) in EXAMPLES.items()]}

    @app.get("/api/v1/organization")
    def organization(admin: Admin, db: DB):
        return {
            "departments": [{"id": d.id, "name": d.name, "parent_id": d.parent_id}
                            for d in db.scalars(select(Department).order_by(Department.name))],
            "roles": [{"id": r.id, "name": r.name, "permission_codes": r.permission_codes, "protected": r.protected}
                      for r in db.scalars(select(Role).order_by(Role.name))],
            "users": [user_data(u) for u in db.scalars(select(User).order_by(User.username))],
            "permissions": [{"code": code, "label": label} for code, label in PERMISSIONS.items()],
        }

    @app.post("/api/v1/departments", status_code=201)
    def create_department(payload: DepartmentInput, admin: Admin, db: DB):
        validate_parent(db, payload.parent_id)
        item = Department(id=str(uuid4()), **payload.model_dump())
        db.add(item); commit_change(db, admin, "department.created", item.id)
        return {"id": item.id}

    @app.put("/api/v1/departments/{item_id}")
    def edit_department(item_id: str, payload: DepartmentInput, admin: Admin, db: DB):
        item = db.get(Department, item_id)
        if not item:
            raise HTTPException(404, "记录不存在")
        validate_parent(db, payload.parent_id, item_id)
        item.name, item.parent_id = payload.name, payload.parent_id
        commit_change(db, admin, "department.updated", item.id)
        return {"id": item.id}

    @app.delete("/api/v1/departments/{item_id}")
    def delete_department(item_id: str, admin: Admin, db: DB):
        item = db.get(Department, item_id)
        if not item:
            raise HTTPException(404, "记录不存在")
        if db.scalar(select(User.id).where(User.department_id == item_id).limit(1)) or db.scalar(select(Department.id).where(Department.parent_id == item_id).limit(1)):
            raise HTTPException(409, "部门仍有用户或下级部门，不能删除")
        db.delete(item); commit_change(db, admin, "department.deleted", item_id)
        return {"deleted": True}

    def validate_codes(payload: RoleInput):
        if set(payload.permission_codes) - PERMISSIONS.keys():
            raise HTTPException(422, "包含未知操作权限")

    @app.post("/api/v1/roles", status_code=201)
    def create_role(payload: RoleInput, admin: Admin, db: DB):
        validate_codes(payload)
        item = Role(id=str(uuid4()), code="custom_" + uuid4().hex, name=payload.name, permission_codes=sorted(set(payload.permission_codes)))
        db.add(item); commit_change(db, admin, "role.created", item.id)
        return {"id": item.id}

    @app.put("/api/v1/roles/{item_id}")
    def edit_role(item_id: str, payload: RoleInput, admin: Admin, db: DB):
        item = db.get(Role, item_id)
        if not item:
            raise HTTPException(404, "记录不存在")
        if item.protected or item_id in {r.id for r in admin.roles}:
            raise HTTPException(403, "不能修改受保护角色或本人所属角色")
        validate_codes(payload)
        item.name, item.permission_codes = payload.name, sorted(set(payload.permission_codes))
        commit_change(db, admin, "role.updated", item.id)
        return {"id": item.id}

    @app.delete("/api/v1/roles/{item_id}")
    def delete_role(item_id: str, admin: Admin, db: DB):
        item = db.get(Role, item_id)
        if not item:
            raise HTTPException(404, "记录不存在")
        if item.protected or db.scalar(select(user_roles.c.user_id).where(user_roles.c.role_id == item_id).limit(1)):
            raise HTTPException(409, "受保护或已分配角色不能删除")
        db.delete(item); commit_change(db, admin, "role.deleted", item_id)
        return {"deleted": True}

    @app.post("/api/v1/users", status_code=201)
    def create_user(payload: UserCreate, admin: Admin, db: DB):
        check_department(db, payload.department_id)
        roles = selected_roles(db, payload.role_ids)
        item = User(id=str(uuid4()), username=payload.username, display_name=payload.display_name,
                    department_id=payload.department_id, roles=roles, password_hash=PASSWORDS.hash(payload.password))
        db.add(item); commit_change(db, admin, "user.created", item.id)
        return {"id": item.id}

    @app.put("/api/v1/users/{item_id}")
    def edit_user(item_id: str, payload: UserUpdate, admin: Admin, db: DB):
        item = db.get(User, item_id)
        if not item:
            raise HTTPException(404, "记录不存在")
        check_department(db, payload.department_id)
        roles = selected_roles(db, payload.role_ids)
        changed_auth = (item.department_id != payload.department_id or item.enabled != payload.enabled
                        or {r.id for r in item.roles} != set(payload.role_ids))
        # 禁止管理员通过给自己改部门/角色来扩大数据权限，也不能禁用自己。
        if item.id == admin.id and changed_auth:
            raise HTTPException(403, "不能修改本人的部门、角色或启用状态")
        item.display_name, item.department_id = payload.display_name, payload.department_id
        item.enabled, item.roles = payload.enabled, roles
        if changed_auth:
            item.token_version += 1
        commit_change(db, admin, "user.updated", item.id)
        return {"id": item.id}

    return app
