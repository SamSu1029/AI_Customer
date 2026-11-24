from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import PASSWORDS, PERMISSIONS
from app.models import Department, PlatformState, Role, User, AuditEvent, Category


def seed(session: Session, password: str) -> None:
    """仅对空业务库执行；不会重置已有账号、密码或权限。"""
    if session.scalar(select(User.id).limit(1)):
        return
    if len(password) < 4:
        raise ValueError("Demo password must contain at least 4 characters")
    departments = [Department(id="dept-root", name="演示公司"),
                   Department(id="dept-sales", name="销售部", parent_id="dept-root"),
                   Department(id="dept-hr", name="人事部", parent_id="dept-root"),
                   Department(id="dept-finance", name="财务部", parent_id="dept-root")]
    # 先写父节点，避免真实 PG 外键依赖数据库插入顺序。
    session.add(departments[0]); session.flush()
    session.add_all(departments[1:]); session.flush()
    roles = [Role(id="role-user", code="user", name="普通用户", permission_codes=["chat.ask"]),
             Role(id="role-manager", code="manager", name="管理层", permission_codes=["chat.ask"]),
             Role(id="role-curator", code="knowledge_admin", name="知识管理员", permission_codes=["chat.ask", "knowledge.write", "knowledge.manage_all", "knowledge.grant", "faq.review", "ops.review"]),
             Role(id="role-admin", code="system_admin", name="系统管理员", permission_codes=list(PERMISSIONS), protected=True)]
    session.add_all(roles); session.flush()
    entries = [("admin", "系统管理员", "dept-root", [roles[3]]),
               ("curator", "知识运营管理员", "dept-hr", [roles[2]]),
               ("alice", "Alice · 销售", "dept-sales", [roles[0]]),
               ("bob", "Bob · 人事", "dept-hr", [roles[0]]),
               ("carol", "Carol · 管理层", "dept-sales", [roles[1]]),
               ("david", "David · 财务", "dept-finance", [roles[0]])]
    encoded = PASSWORDS.hash(password)
    for username, name, dept, assigned in entries:
        session.add(User(id=f"user-{username}", username=username, display_name=name,
                         password_hash=encoded, department_id=dept, roles=assigned))
    session.add(PlatformState(id=1, security_epoch=1, faq_epoch=1))
    if session.get(Category, "default") is None:
        session.add(Category(id="default", name="默认分类"))
    session.add(AuditEvent(id=str(uuid4()), event_type="seed.created", details={"synthetic": True, "users": len(entries)}))
    session.commit()
