from sqlalchemy.orm import Session
from app.config import Settings
from app.seed import seed
from app.database import make_engine

settings = Settings()
engine = make_engine(settings)
with Session(engine) as session:
    seed(session, settings.demo_password.get_secret_value())
print("Demo seed checked; existing users/passwords were not reset.")
