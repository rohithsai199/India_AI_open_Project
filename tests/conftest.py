import os
import sys
from pathlib import Path

# Ensure project root is on sys.path and use isolated test SQLite DB
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["DATABASE_URL"] = "sqlite:///./test_tomato_live.db"
os.environ["ENABLE_EVAL_HOOKS"] = "true"
os.environ["PAYMENT_WEBHOOK_SECRET"] = "whsec_aiopen_r2_test"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["DISPATCH_OFFER_TIMEOUT_SECONDS"] = "2"
os.environ["RIDER_OFFLINE_SECONDS"] = "60"

import pytest
from app.database import Base, engine
from app.services.location_store import location_store


@pytest.fixture(autouse=True)
def clean_db_and_store():
    location_store.reset()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    location_store.reset()
