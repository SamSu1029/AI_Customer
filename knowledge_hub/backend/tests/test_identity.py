import jwt
import pytest
from sqlalchemy import select

from app.auth import ReadScope, can_read
from app.models import AuditEvent, User, Department


def test_login_does_not_trust_client_claims(client, login, setup):
    assert client.get("/api/v1/auth/me").status_code == 401
    response = client.post("/api/v1/auth/login", json={"username":"alice", "password":"incorrect"})
    assert response.status_code == 401
    assert "incorrect" not in response.text
    secret = setup[1].demo_password.get_secret_value()
    response = client.post("/api/v1/auth/login", json={"username":"alice", "password":secret, "role":"admin"})
    assert response.status_code == 422 and secret not in response.text
    header = login("alice")
    claims = jwt.decode(header["Authorization"][7:], options={"verify_signature":False})
    assert set(claims) == {"sub","ver","iat","exp","iss","aud"}
    assert client.get("/api/v1/auth/me",headers=header).json()["username"] == "alice"


def test_password_change_requires_identity_and_correct_current_password(client, login, setup):
    password_url = "/api/v1/auth/password"
    payload = {"current_password": "wrong password", "new_password": "0123"}
    assert client.post(password_url, json=payload).status_code == 401
    headers = login("alice")
    with setup[2]() as db:
        alice = db.get(User, "user-alice")
        old_hash, old_version = alice.password_hash, alice.token_version
    wrong = client.post(password_url, headers=headers, json=payload)
    assert wrong.status_code == 400 and wrong.json() == {"message": "当前密码不正确"}
    assert client.post(password_url, headers=headers, json={**payload, "user_id": "user-bob"}).status_code == 422
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    with setup[2]() as db:
        alice = db.get(User, "user-alice")
        assert (alice.password_hash, alice.token_version) == (old_hash, old_version)
        assert db.scalar(select(AuditEvent).where(AuditEvent.event_type == "auth.password_changed")) is None


def test_password_change_keeps_whitespace_and_invalidates_old_token(client, login, setup):
    password_url = "/api/v1/auth/password"
    current_password = setup[1].demo_password.get_secret_value()
    headers = login("alice")
    invalid = client.post(password_url, headers=headers, json={
        "current_password": current_password, "new_password": "123",
    })
    assert invalid.status_code == 422 and current_password not in invalid.text

    new_password = " aB "
    changed = client.post(password_url, headers=headers, json={
        "current_password": current_password, "new_password": new_password,
    })
    assert changed.status_code == 200 and changed.json() == {"password_changed": True}
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    login_url = "/api/v1/auth/login"
    assert client.post(login_url, json={"username": "alice", "password": current_password}).status_code == 401
    assert client.post(login_url, json={"username": "alice", "password": new_password.strip()}).status_code == 401
    fresh = client.post(login_url, json={"username": "alice", "password": new_password})
    assert fresh.status_code == 200
    assert client.get("/api/v1/auth/me", headers={
        "Authorization": "Bearer " + fresh.json()["access_token"],
    }).status_code == 200
    with setup[2]() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.event_type == "auth.password_changed"))
        assert event.actor_id == event.object_id == "user-alice"
        assert event.details == {}


def test_backend_rbac_cannot_be_bypassed(client, login):
    user = login("alice")
    assert client.get("/api/v1/organization",headers=user).status_code == 403
    assert client.post("/api/v1/departments",headers=user,json={"name":"非法部门"}).status_code == 403
    assert client.post("/api/v1/roles",headers=user,json={"name":"非法角色","permission_codes":["admin.organization"]}).status_code == 403
    assert client.get("/api/v1/organization",headers=login("admin")).status_code == 200


@pytest.mark.parametrize("username,allowed", [
    ("alice", {"global","personal"}), ("bob", {"global","department","mixed"}),
    ("carol", {"global","role","mixed"}), ("admin", {"global","department","role","personal","mixed","private"}),
])
def test_four_dimensions_or_and_default_deny(client, login, username, allowed):
    data=client.get("/api/v1/access/examples",headers=login(username)).json()
    assert data["synthetic"] is True
    assert {x["id"] for x in data["items"] if x["allowed"]} == allowed


def test_no_department_inheritance_and_lifecycle(setup):
    with setup[2]() as db:
        user=db.get(User,"user-bob")
        assert not can_read(user,ReadScope(departments=frozenset({"dept-root"})))
        assert not can_read(user,ReadScope(global_access=True,ready=False))
        assert not can_read(user,ReadScope(global_access=True,deleted=True))
        user.enabled=False
        assert not can_read(user,ReadScope(global_access=True))


def test_user_disable_invalidates_existing_token(client, login):
    user=login("alice"); admin=login("admin")
    body={"display_name":"Alice","department_id":"dept-sales","role_ids":["role-user"],"enabled":False}
    assert client.put("/api/v1/users/user-alice",headers=admin,json=body).status_code == 200
    assert client.get("/api/v1/auth/me",headers=user).status_code == 401
    body["enabled"]=True
    assert client.put("/api/v1/users/user-alice",headers=admin,json=body).status_code == 200
    assert client.get("/api/v1/auth/me",headers=user).status_code == 401
    assert client.get("/api/v1/auth/me",headers=login("alice")).status_code == 200


def test_role_changes_apply_to_current_identity(client, login):
    user=login("alice"); admin=login("admin")
    before=client.get("/api/v1/auth/me",headers=user).json()
    response=client.put("/api/v1/roles/role-user",headers=admin,json={"name":"普通用户","permission_codes":[]})
    assert response.status_code == 200
    after=client.get("/api/v1/auth/me",headers=user).json()
    assert before["permissions"] == ["chat.ask"] and after["permissions"] == []
    assert after["security_epoch"] > before["security_epoch"]


def test_self_escalation_and_protected_role_rejected(client,login):
    admin=login("admin")
    assert client.put("/api/v1/users/user-admin",headers=admin,json={"display_name":"管理","department_id":"dept-hr","role_ids":["role-admin"],"enabled":True}).status_code == 403
    assert client.put("/api/v1/roles/role-admin",headers=admin,json={"name":"管理","permission_codes":[]}).status_code == 403


def test_department_crud_cycle_and_reference_guard(client,login):
    admin=login("admin")
    assert client.put("/api/v1/departments/dept-root",headers=admin,json={"name":"演示公司","parent_id":"dept-sales"}).status_code == 422
    assert client.delete("/api/v1/departments/dept-hr",headers=admin).status_code == 409
    response=client.post("/api/v1/departments",headers=admin,json={"name":"验收临时部门","parent_id":"dept-sales"})
    assert response.status_code == 201
    item=response.json()["id"]
    assert client.put("/api/v1/departments/"+item,headers=admin,json={"name":"验收改名","parent_id":None}).status_code == 200
    assert client.delete("/api/v1/departments/"+item,headers=admin).status_code == 200


def test_role_create_edit_delete_and_unknown_permission(client,login):
    admin=login("admin")
    assert client.post("/api/v1/roles",headers=admin,json={"name":"无效","permission_codes":["super.admin"]}).status_code == 422
    response=client.post("/api/v1/roles",headers=admin,json={"name":"验收角色","permission_codes":["chat.ask"]})
    assert response.status_code == 201
    item=response.json()["id"]
    assert client.put("/api/v1/roles/"+item,headers=admin,json={"name":"验收角色改名","permission_codes":[]}).status_code == 200
    assert client.delete("/api/v1/roles/"+item,headers=admin).status_code == 200
    assert client.delete("/api/v1/roles/role-user",headers=admin).status_code == 409


def test_user_creation_hashes_password_and_rejects_unknown_role(client,login,setup):
    admin=login("admin")
    body={"username":"test.member","display_name":"验收用户","password":"1234","department_id":"dept-finance","role_ids":["missing"]}
    assert client.post("/api/v1/users",headers=admin,json=body).status_code == 422
    body["role_ids"]=["role-user"]
    assert client.post("/api/v1/users",headers=admin,json={**body,"password":"123"}).status_code == 422
    response=client.post("/api/v1/users",headers=admin,json=body)
    assert response.status_code == 201
    assert body["password"] not in response.text
    assert client.post("/api/v1/auth/login",json={"username":body["username"],"password":body["password"]}).status_code == 200
    with setup[2]() as db:
        user=db.get(User,response.json()["id"])
        assert user.password_hash.startswith("$argon2id$")
        assert db.scalar(select(AuditEvent).where(AuditEvent.object_id==user.id)).event_type == "user.created"
