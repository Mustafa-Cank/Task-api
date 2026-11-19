FROM python:3.12.16-slim-bookworm

# no .pyc files, and logs show up right away
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# fixed ids, so files and volumes always get the same owner
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

# only the runtime packages, the dev tools stay out of the image
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# only what the app needs to run. files stay owned by root, so the app can't change them
COPY alembic.ini .
COPY alembic ./alembic
COPY app ./app
COPY docker/logging.json ./docker/logging.json
COPY --chmod=755 docker/start.sh ./docker/start.sh

USER 10001:10001

EXPOSE 8000

# python is already in the image, so no curl needed. urlopen raises on
# anything that is not 2xx, the check then exits with 1
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4); sys.exit(0 if r.status == 200 else 1)"]

# SECRET_KEY and DATABASE_URL come from the environment at run time
CMD ["./docker/start.sh"]
