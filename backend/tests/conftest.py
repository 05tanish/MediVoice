import os
import tempfile

_test_db = tempfile.NamedTemporaryFile(prefix="medivoice-test-", suffix=".sqlite", delete=False)
_test_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_test_db.name}"
