# ==========================================
# Stage 1️⃣ Builder
# ==========================================
FROM registry.access.redhat.com/hi/python:latest-builder AS builder
USER root
WORKDIR /app

# The hardened runtime is distroless: install native dependencies in this
# builder, then copy only their shared-library closure and fonts forward.
RUN dnf install -y gettext pango fontconfig dejavu-sans-fonts && dnf clean all && \
    runtime_root=/opt/weasyprint-runtime && \
    mkdir -p "$runtime_root" && \
    queue="/usr/lib64/libgobject-2.0.so.0 /usr/lib64/libpango-1.0.so.0 /usr/lib64/libharfbuzz.so.0 /usr/lib64/libfontconfig.so.1 /usr/lib64/libpangoft2-1.0.so.0" && \
    while [ -n "$queue" ]; do \
      next=""; \
      for library in $queue; do \
        target="$runtime_root$library"; \
        if [ -f "$library" ] && [ ! -e "$target" ]; then \
          mkdir -p "$(dirname "$target")"; \
          cp -L "$library" "$target"; \
          next="$next $(ldd "$library" | awk '/=> \/[^ ]+/ { print $3 } /^\/[^ ]+/ { print $1 }')"; \
        fi; \
      done; \
      queue="$next"; \
    done && \
    fc-cache -f && \
    mkdir -p "$runtime_root/etc" "$runtime_root/usr/share" "$runtime_root/var/cache" && \
    cp -a /etc/fonts "$runtime_root/etc/" && \
    cp -a /usr/share/fonts "$runtime_root/usr/share/" && \
    cp -a /usr/share/fontconfig "$runtime_root/usr/share/" && \
    cp -a /var/cache/fontconfig "$runtime_root/var/cache/"

# Create virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install pip requirements directly into the venv
COPY requirements.txt .
RUN pip install --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Compile Django translations (this requires gettext)
# We do this here so the final image only gets the compiled .mo files
RUN SECRET_KEY=build-time-only-not-for-runtime \
    ALLOWED_HOSTS=localhost \
    python manage.py compilemessages

RUN mkdir -p /data/genview

# ==========================================
# Stage 2️⃣ Final (Rootless & Hardened)
# ==========================================
FROM registry.access.redhat.com/hi/python:latest AS final

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER root
WORKDIR /usr/src/app

# Copy the venv from builder
COPY --from=builder --chown=1001:0 /opt/venv /opt/venv

# The runtime image has no package manager or shell.  Bring only the native
# Pango stack and fonts required by WeasyPrint from the builder.
COPY --from=builder /opt/weasyprint-runtime/ /

# Copy the application code (now containing compiled translations)
COPY --from=builder --chown=1001:0 /app /usr/src/app

# Set up the volume mount point with correct permissions
COPY --from=builder --chown=1001:0 /data/genview /data/genview

# Switch to the default rootless user provided by Red Hat
USER 1001

VOLUME /data/genview

# Execute the entrypoint via the venv's Python binary
ENTRYPOINT ["python", "docker-entrypoint.py"]

#CMD ["python", "manage.py", "runserver", "0.0.0.0:8003"]
CMD ["gunicorn", "rootnode.wsgi:application", "--bind", "0.0.0.0:8003", "--workers", "3", "--access-logfile", "-", "--error-logfile", "-"]
