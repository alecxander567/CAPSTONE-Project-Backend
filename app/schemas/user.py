from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional
from datetime import datetime
import re

from app.models.user import UserRole, YearLevel


# ---------- Reusable validators ----------

def _clean_middle_initial(v):
    """Allow empty/None, otherwise must be a single letter A–Z."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if v == "":
            return None
        if not re.fullmatch(r"[A-Za-z]", v):
            raise ValueError("Middle initial must be a single letter (A–Z)")
        return v.upper()
    raise ValueError("Middle initial must be a single letter (A–Z)")


def _clean_student_id(v):
    """Allow None/empty, otherwise digits only."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if v == "":
            return None
        if not re.fullmatch(r"\d+", v):
            raise ValueError("Student ID must contain numbers only")
        return v
    raise ValueError("Student ID must contain numbers only")


# ---------- Schemas ----------

class UserCreate(BaseModel):
    student_id_no: Optional[str] = None
    first_name: str
    last_name: str
    middle_initial: Optional[str] = None
    program_id: Optional[int] = None
    year_level: Optional[YearLevel] = None
    email: EmailStr
    password: str
    confirm_password: str
    role: UserRole = UserRole.STUDENT

    @field_validator("middle_initial", mode="before")
    @classmethod
    def validate_middle_initial(cls, v):
        return _clean_middle_initial(v)

    @field_validator("student_id_no", mode="before")
    @classmethod
    def validate_student_id(cls, v):
        return _clean_student_id(v)

    @field_validator("first_name", "last_name")
    @classmethod
    def validate_names(cls, v):
        if not v or not v.strip():
            raise ValueError("This field is required")
        return v.strip()

    @field_validator("password")
    @classmethod
    def validate_password(cls, v):
        if not v or len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        return v

    @field_validator("confirm_password")
    @classmethod
    def validate_confirm_password(cls, v, info):
        password = info.data.get("password")
        if password is not None and v != password:
            raise ValueError("Passwords do not match")
        return v


class UserResponse(BaseModel):
    id: int
    student_id_no: Optional[str]
    first_name: str
    last_name: str
    middle_initial: Optional[str]
    program: Optional[str] = None
    year_level: Optional[YearLevel]
    email: Optional[str] = None
    profile_image: Optional[str]
    role: str
    fingerprint_status: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: Optional[datetime] = None

    @field_validator("program", mode="before")
    @classmethod
    def extract_program_code(cls, v):
        if hasattr(v, "code"):
            return v.code
        return v

    class Config:
        from_attributes = True


class UserLogin(BaseModel):
    student_id_no: str
    password: str


class UserProfileUpdate(BaseModel):
    student_id_no: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    middle_initial: Optional[str] = None
    email: Optional[EmailStr] = None
    program: Optional[str] = None
    year_level: Optional[str] = None
    profile_image: Optional[str] = None

    @field_validator("middle_initial", mode="before")
    @classmethod
    def validate_middle_initial(cls, v):
        return _clean_middle_initial(v)

    @field_validator("student_id_no", mode="before")
    @classmethod
    def validate_student_id(cls, v):
        return _clean_student_id(v)

    class Config:
        from_attributes = True


class AdminUserUpdate(BaseModel):
    """Schema for admins editing another user's profile."""
    student_id_no: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    middle_initial: Optional[str] = None
    email: Optional[EmailStr] = None
    program: Optional[str] = None
    year_level: Optional[str] = None

    @field_validator("middle_initial", mode="before")
    @classmethod
    def validate_middle_initial(cls, v):
        return _clean_middle_initial(v)

    @field_validator("student_id_no", mode="before")
    @classmethod
    def validate_student_id(cls, v):
        return _clean_student_id(v)

    class Config:
        from_attributes = True