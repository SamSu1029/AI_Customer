from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Id = Annotated[str, StringConstraints(min_length=1, max_length=36)]
Password = Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=128)]
NewPassword = Annotated[str, StringConstraints(strip_whitespace=False, min_length=4, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Password


class PasswordChange(Input):
    current_password: Password
    new_password: NewPassword


class DepartmentInput(Input):
    name: Name
    parent_id: Id | None = None


class RoleInput(Input):
    name: Name
    permission_codes: list[str] = Field(max_length=30)


class UserCreate(Input):
    username: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{2,63}$")]
    display_name: Name
    password: NewPassword
    department_id: Id
    role_ids: list[Id] = Field(max_length=20)


class UserUpdate(Input):
    display_name: Name
    department_id: Id
    role_ids: list[Id] = Field(max_length=20)
    enabled: bool
