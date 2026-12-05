FROM python:3.12-slim
WORKDIR /app
COPY services/backend/app.py ./app.py
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home netpulse
USER netpulse
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "app.py"]
