# RadioLib control test (builds on the Pi; needs internet during build only).
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git ca-certificates \
    && (apt-get install -y --no-install-recommends liblgpio-dev \
        || (git clone --depth 1 https://github.com/joan2937/lg /tmp/lg && make -C /tmp/lg && make -C /tmp/lg install && ldconfig)) \
    && rm -rf /var/lib/apt/lists/*
# Pinned to the RadioLib revision this test was written against
RUN git init /opt/RadioLib && cd /opt/RadioLib \
    && git fetch --depth 1 https://github.com/jgromes/RadioLib f7aa502d75324e79db343fbac297f533d5350f2f \
    && git checkout -q FETCH_HEAD
WORKDIR /src
COPY main.cpp CMakeLists.txt run.sh ./
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j1 && cp build/rl_test .
CMD ["./run.sh"]
