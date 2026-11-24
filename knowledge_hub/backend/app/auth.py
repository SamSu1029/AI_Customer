from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError

from app.models import User

PASSWORDS = PasswordHasher()
PERMISSIONS = {
    "chat.ask": "AI 问答", "knowledge.write": "维护知识", "knowledge.grant": "配置知识授权",
    "knowledge.manage_all": "管理全部知识", "faq.review": "审核发布 FAQ", "ops.review": "运营日志与缺口",
    "dashboard.view": "运营看板", "admin.organization": "组织与功能授权", "settings.model": "查看模型配置",
}


def permissions(user: User) -> set[str]:
    if is_system_admin(user):
        return set(PERMISSIONS)
    return {code for role in user.roles for code in role.permission_codes}


def is_system_admin(user: User) -> bool:
    return any(role.code == "system_admin" for role in user.roles)


def verify_password(password: str, encoded: str) -> bool:
    try:
        return PASSWORDS.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def make_token(user: User, secret: str, minutes: int) -> str:
    now = datetime.now(timezone.utc)
    # token 不携带部门或角色，当前权限必须每次从数据库读取。
    return jwt.encode({"sub": user.id, "ver": user.token_version, "iat": now,
                       "exp": now + timedelta(minutes=minutes), "iss": "knowledge-hub", "aud": "hub-web"},
                      secret, algorithm="HS256")


@dataclass(frozen=True)
class ReadScope:
    enabled: bool = True
    ready: bool = True
    deleted: bool = False
    global_access: bool = False
    departments: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()
    users: frozenset[str] = frozenset()


def can_read(user: User, scope: ReadScope) -> bool:
    """系统管理员可读全部有效知识；其余用户四维OR，直属部门不向下继承。"""
    if not user.enabled or not scope.enabled or not scope.ready or scope.deleted:
        return False
    return bool(is_system_admin(user) or scope.global_access or user.department_id in scope.departments
                or {role.id for role in user.roles} & scope.roles or user.id in scope.users)


# P01 只有明确标注的权限样例，不创建假文档、假切片或索引状态。
EXAMPLES = {
    "global": ("全局公开", ReadScope(global_access=True)),
    "department": ("人事直属部门", ReadScope(departments=frozenset({"dept-hr"}))),
    "role": ("管理层角色", ReadScope(roles=frozenset({"role-manager"}))),
    "personal": ("指定个人 Alice", ReadScope(users=frozenset({"user-alice"}))),
    "mixed": ("人事部门 OR 管理层", ReadScope(departments=frozenset({"dept-hr"}), roles=frozenset({"role-manager"}))),
    "private": ("未配置任何授权", ReadScope()),
    "disabled": ("已禁用的公开单元", ReadScope(global_access=True, enabled=False)),
}
