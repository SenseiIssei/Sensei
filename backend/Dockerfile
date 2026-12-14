# Sensei backend.
#
# Packages are installed into a virtualenv at a fixed path rather than into the
# interpreter's own site-packages. That is not stylistic: the previous version
# copied `/usr/local/lib/python3.12/site-packages` by name, so any base-image
# bump left the packages in a directory the new interpreter does not search,
# and the image built successfully while being completely broken. Dependabot
# only ever rewrites the `FROM` lines, so that bug was guaranteed to recur.
#
# Both base images are pinned by digest, so a build means the same bytes every
# time. Dependabot moves both lines together when Docker publishes a new one.
# The finished image holds no pip: the server never installs anything, and the
# pip of the base image brought old copies of setuptools, urllib3 and msgpack
# that the scanner rightly complained about.

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl && \
    rm -rf /var/lib/apt/lists/*

RUN python -m venv --without-pip /opt/venv

COPY pyproject.toml ./
COPY sensei/ ./sensei/
RUN pip install --no-cache-dir --python /opt/venv/bin/python .

# ── Production image ──────────────────────────────────────────
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app

# upgrade: the security fixes Debian shipped after the base image was built.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    curl && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip uninstall -y pip setuptools wheel && \
    rm -rf "$(python -c 'import ensurepip, os; print(os.path.dirname(ensurepip.__file__))')"

# One self-contained tree, no version-numbered paths to keep in sync.
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Create non-root user for security
RUN useradd -m -u 1000 sensei && chown -R sensei:sensei /app

# A named volume takes its owner from the directory it is mounted over. Without
# these, Docker creates them as root and the server cannot write its own data.
RUN install -d -o sensei -g sensei -m 700 \
    /home/sensei/.sensei /home/sensei/.sensei/memory /home/sensei/.sensei/sessions
USER sensei

EXPOSE 7000

HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=15s \
    CMD curl -f http://localhost:7000/health || exit 1

# 0.0.0.0 is correct *here* and only here: inside a container the isolation
# boundary is the container itself, and the port is published deliberately.
# The application default is 127.0.0.1 — see sensei/config.py.
CMD ["uvicorn", "sensei.main:app", "--host", "0.0.0.0", "--port", "7000"]
