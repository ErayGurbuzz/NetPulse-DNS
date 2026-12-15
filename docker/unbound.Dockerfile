FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends unbound \
    && rm -rf /var/lib/apt/lists/*
COPY config/unbound.conf /etc/unbound/lab.conf
USER unbound
CMD ["unbound", "-d", "-c", "/etc/unbound/lab.conf"]
