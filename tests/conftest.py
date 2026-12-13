import os

# Рабочий DATABASE_URL может быть задан в оболочке разработчика
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")
