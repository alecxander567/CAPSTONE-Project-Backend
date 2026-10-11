from pydantic import BaseModel, EmailStr, Field


class ForgotPasswordSchema(BaseModel):
    email: EmailStr = Field(..., example="user@example.com")


class ResetPasswordSchema(BaseModel):
    token: str = Field(..., example="your-reset-token")
    new_password: str = Field(..., min_length=8, example="newpassword123")