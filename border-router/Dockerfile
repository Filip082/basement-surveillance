# LoRa border router for Raspberry Pi 4B (arm64 / armv7).
# Python version is a build arg; 3.15 is the default.
#   docker build --build-arg PYTHON_VERSION=3.14 .   (fallback if 3.15 tags are unavailable)
ARG PYTHON_VERSION=3.15

FROM python:${PYTHON_VERSION}-slim AS build
# spidev and gpiod have no wheels for every Python/arch, so they are compiled here.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libgpiod-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:${PYTHON_VERSION}-slim
# runtime library for the gpiod bindings (libgpiod v2 = libgpiod3 on Debian 13)
RUN apt-get update && apt-get install -y --no-install-recommends libgpiod3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /install /usr/local
WORKDIR /app
COPY src/ /app/src/
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1
CMD ["python", "-m", "border_router"]
